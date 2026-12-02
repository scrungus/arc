"""SQLite owns state, immutable inputs, and evidence. One active target slot."""
import contextlib
import hashlib
import json
import os
import platform
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

EVAL = Path(__file__).with_name("evaluator.py")
ROOT = EVAL.parent.parent
METHODS = {"index": "Precompute exact counts; reduce total inspections including build.",
           "constant": "A constant answer eliminates inspections; test correctness first."}


def pack(x):
    return json.dumps(x, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(b):
    return hashlib.sha256(b).hexdigest()


def revision():
    return subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()


class Lab:
    def __init__(self, home):
        self.home = Path(home).resolve()
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.home/"lab.sqlite", isolation_level=None, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1):
            raise ValueError("unsupported database version")
        self.db.executescript("""
        BEGIN IMMEDIATE;
        CREATE TABLE IF NOT EXISTS blobs(hash TEXT PRIMARY KEY, data BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS campaigns(id TEXT PRIMARY KEY, brief TEXT NOT NULL,
          state TEXT NOT NULL, version INTEGER NOT NULL, approved TEXT, incumbent TEXT);
        CREATE TABLE IF NOT EXISTS manifests(c TEXT, v INTEGER, body TEXT NOT NULL,
          PRIMARY KEY(c,v));
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, c TEXT, ts REAL, kind TEXT, body TEXT);
        CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, c TEXT NOT NULL, v INTEGER,
          method TEXT, target TEXT, state TEXT, created REAL, lease REAL, artifact TEXT, reason TEXT,
          UNIQUE(c,v,method));
        PRAGMA user_version=1;
        COMMIT;""")

    @contextlib.contextmanager
    def tx(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def event(self, c, kind, body):
        self.db.execute("INSERT INTO events(c,ts,kind,body) VALUES(?,?,?,?)",
                        (c,time.time(),kind,pack(body)))

    def blob(self, data):
        h = digest(data)
        self.db.execute("INSERT OR IGNORE INTO blobs VALUES(?,?)",(h,data))
        return h

    def read(self, h):
        row = self.db.execute("SELECT data FROM blobs WHERE hash=?",(h,)).fetchone()
        if not row or digest(row[0]) != h:
            raise ValueError("missing or corrupt artifact")
        return row[0]

    def campaign(self,c):
        row = self.db.execute("SELECT * FROM campaigns WHERE id=?",(c,)).fetchone()
        if not row:
            raise ValueError("unknown campaign")
        return dict(row)

    def manifest(self,c):
        row = self.campaign(c)
        return json.loads(self.db.execute("SELECT body FROM manifests WHERE c=? AND v=?",
                                          (c,row["version"])).fetchone()[0])

    def create(self,brief,task):
        if not 0 < len(brief) <= 65536 or not brief.decode().strip():
            raise ValueError("expected a nonempty Markdown brief up to 64 KiB")
        if task not in ("unassigned","lookup","count"):
            raise ValueError("unknown fixture")
        c = uuid.uuid4().hex[:16]
        m = dict(schema=1,question=brief.decode().strip().splitlines()[0].lstrip("# "),
                 brief_sha256=digest(brief),task=task,assumptions=["Synthetic CPU diagnostic only"],
                 unresolved=["Operator selects a suitable evaluator and allowance"],
                 baseline="scan",objective="minimize inspections including preprocessing",
                 gate="exact answers on every case; fewer inspections on every repetition",
                 hypotheses=METHODS,seeds=[19,47,83],dataset="synthetic-v1",
                 evaluator=digest(EVAL.read_bytes()),source=revision(),target="local",
                 max_trials=0,network=[],sessions=0,concurrency=1,timeout_seconds=4)
        with self.tx():
            self.blob(brief)
            self.blob(EVAL.read_bytes())
            self.db.execute("INSERT INTO campaigns VALUES(?,?,'draft',1,NULL,NULL)",(c,m["brief_sha256"]))
            self.db.execute("INSERT INTO manifests VALUES(?,1,?)",(c,pack(m)))
            self.event(c,"import",{"brief":m["brief_sha256"]})
        return c

    def configure(self,c,task,trials,target):
        if task not in ("lookup","count") or type(trials)!=int or not 1<=trials<=8 or target not in ("local","mock"):
            raise ValueError("unsupported allowance, evaluator or target")
        with self.tx():
            row=self.campaign(c)
            if self.db.execute("SELECT 1 FROM jobs WHERE c=?",(c,)).fetchone():
                raise ValueError("fork a new campaign to amend a contract after dispatch")
            m=self.manifest(c)
            m.update(task=task,max_trials=trials,target=target,unresolved=[])
            v=row["version"]+1
            self.db.execute("INSERT INTO manifests VALUES(?,?,?)",(c,v,pack(m)))
            self.db.execute("UPDATE campaigns SET version=?,approved=NULL,state='draft' WHERE id=?",(v,c))
            self.event(c,"proposal",{"version":v})
        return m

    def verify(self,c):
        m=self.manifest(c)
        self.read(m["brief_sha256"])
        if self.read(m["evaluator"])!=EVAL.read_bytes() or m['source']!=revision():
            raise ValueError("source/evaluator changed; use pinned checkout")
        if m["unresolved"] or not m["max_trials"]:
            raise ValueError("choose a synthetic fixture and explicit allowance with configure")
        return digest(pack(m).encode())

    def action(self,c,verb,note=""):
        transitions={"approve":({"draft"},"ready"),"pause":({"ready","running"},"paused"),
                     "resume":({"paused"},"ready"),"stop":({"ready","paused","running","blocked"},"stopped")}
        with self.tx():
            row=self.campaign(c)
            if verb=="steer":
                if not 0<len(note.encode())<=4096: raise ValueError("invalid steering note")
                self.event(c,verb,{"note":note})
                if row["state"] in ("ready","running"):
                    self.db.execute("UPDATE campaigns SET state='paused' WHERE id=?",(c,))
                return
            allowed,state=transitions[verb]
            if row["state"] not in allowed: raise ValueError("invalid transition")
            if verb=="approve":
                h=self.verify(c)
                if note!=h: raise ValueError("approval must match reviewed manifest digest")
                self.db.execute("UPDATE campaigns SET approved=? WHERE id=?",(h,c))
            self.db.execute("UPDATE campaigns SET state=? WHERE id=?",(state,c))
            self.event(c,verb,{"state":state,"approval":note if verb=="approve" else None})

    def quote(self,c,method,target):
        m=self.manifest(c); row=self.campaign(c)
        if method not in METHODS or target!=m["target"]:raise ValueError("capability denied")
        if row["state"] not in ("ready","running") or row["approved"]!=self.verify(c):
            raise ValueError("dispatch disabled")
        count=self.db.execute("SELECT count(*) FROM jobs WHERE c=?",(c,)).fetchone()[0]
        if count>=m["max_trials"]:raise ValueError("trial quota exhausted")
        if self.db.execute("SELECT 1 FROM jobs WHERE state IN ('queued','evaluating') AND (target=? OR c=?)",(target,c)).fetchone():
            raise ValueError("capacity reserved")
        return {"trial_units":1,"timeout_seconds":m["timeout_seconds"],"target":target}

    def submit(self,c,method,target):
        with self.tx():
            row=self.campaign(c); m=self.manifest(c)
            key=digest(pack([c,row["version"],row["approved"],method,target,m["seeds"],platform.machine()]).encode())
            if self.db.execute("SELECT 1 FROM jobs WHERE id=?",(key,)).fetchone():return key
            self.quote(c,method,target)
            self.db.execute("INSERT INTO jobs VALUES(?,?,?,?,?,'queued',?,NULL,NULL,NULL)",
                            (key,c,row["version"],method,target,time.time()))
            self.event(c,"reserved",{"job":key,"hypothesis":method,"prediction":METHODS[method]})
            return key

    def job(self,j):
        row=self.db.execute("SELECT * FROM jobs WHERE id=?",(j,)).fetchone()
        if not row:raise ValueError("unknown job")
        return dict(row)

    def cancel(self,j):
        with self.tx():
            row=self.job(j)
            if row["state"]!="queued":raise ValueError("only queued jobs can be cancelled; active tests drain")
            self.db.execute("UPDATE jobs SET state='cancelled' WHERE id=?",(j,))
            self.event(row["c"],"cancelled",{"job":j})

    def execute(self,j):
        with self.tx():
            row=self.job(j); c=row["c"]; m=self.manifest(c)
            if row["state"]!="queued":return row
            if self.campaign(c)["state"] not in ("ready","running"):raise ValueError("dispatch disabled")
            self.verify(c)
            self.db.execute("UPDATE jobs SET state='evaluating',lease=? WHERE id=?",(time.time()+15,j))
            self.db.execute("UPDATE campaigns SET state='running' WHERE id=?",(c,))
            self.event(c,"evaluating",{"job":j})
        try:
            plan={"task":m["task"],"candidate":row["method"],"seeds":m["seeds"]}
            with tempfile.TemporaryDirectory() as tmp:
                evaluator=Path(tmp)/"eval.py"
                evaluator.write_bytes(self.read(m["evaluator"]))
                result=subprocess.run([sys.executable,"-I","-B",str(evaluator)],input=pack(plan),
                    capture_output=True,text=True,timeout=m["timeout_seconds"],check=True,cwd=tmp,env={})
            raw=json.loads(result.stdout)
            accepted=all(y["errors"]==0 and y["inspections"]<x["inspections"]
                         for x,y in zip(raw["scan"],raw[row["method"]],strict=True))
            with self.tx():
                if self.job(j)["state"]!="evaluating":raise ValueError("lease reconciled")
                artifact=self.blob(pack({"plan":plan,"raw":raw,"platform":platform.platform(),
                                         "python":platform.python_version(),"source":m["source"]}).encode())
                decision="accepted" if accepted else "rejected"
                self.db.execute("UPDATE jobs SET state='completed',artifact=?,reason=? WHERE id=?",(artifact,decision,j))
                if accepted:self.db.execute("UPDATE campaigns SET incumbent=? WHERE id=?",(j,c))
                self.event(c,decision,{"job":j,"evidence":artifact})
        except Exception as e:
            with self.tx():
                self.db.execute("UPDATE jobs SET state='failed',reason=? WHERE id=? AND state='evaluating'",(type(e).__name__,j))
                self.event(c,"evaluation_error",{"job":j,"error":type(e).__name__})
            raise
        return self.job(j)

    def recover(self):
        with self.tx():
            for row in self.db.execute("SELECT * FROM jobs WHERE state='evaluating' AND lease<?",(time.time(),)).fetchall():
                self.db.execute("UPDATE jobs SET state='blocked',reason='ambiguous completion' WHERE id=?",(row["id"],))
                self.db.execute("UPDATE campaigns SET state='blocked' WHERE id=? AND state IN ('ready','running')",(row["c"],))
                self.event(row["c"],"expired_lease",{"job":row["id"]})

    def run(self,c,once=False):
        self.recover()
        for method in METHODS:
            if self.campaign(c)["state"] not in ("running","ready"):break
            existing=self.db.execute("SELECT id,state FROM jobs WHERE c=? AND method=?",(c,method)).fetchone()
            if existing and existing["state"]!="queued":
                if existing["state"]=="completed":continue
                break
            if not existing and len(self.report(c)["jobs"])>=self.manifest(c)["max_trials"]:break
            job=self.submit(c,method,self.manifest(c)["target"])
            self.execute(job)
            if once:return self.report(c)
        with self.tx():
            jobs=self.report(c)["jobs"]
            if self.campaign(c)["state"] in ("running","ready") and jobs and all(j["state"]=="completed" for j in jobs):
                self.db.execute("UPDATE campaigns SET state='completed' WHERE id=?",(c,))
                self.event(c,"finished",{"trials":len(jobs)})
        return self.report(c)

    def report(self,c):
        row=self.campaign(c)
        jobs=[dict(x) for x in self.db.execute("SELECT * FROM jobs WHERE c=? ORDER BY created",(c,))]
        events=[dict(x) for x in self.db.execute("SELECT * FROM events WHERE c=? ORDER BY id",(c,))]
        m=self.manifest(c)
        return {**row,"manifest":m,"jobs":jobs,"timeline":events,"usage":{"reserved":sum(
            j["state"] in ("queued","evaluating") for j in jobs),"trial_units_charged":len(jobs),
            "available":m["max_trials"]-len(jobs),"codex_sessions":0,"provider_balance":None},
            "evidence":{j["artifact"]:json.loads(self.read(j["artifact"])) for j in jobs if j["artifact"]}}
