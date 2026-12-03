"""SQLite owns state, immutable inputs, and evidence. One active target slot."""

import contextlib
import hashlib
import json
import platform
import sqlite3
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

from .snapshots import checkpoint
from .executor import evaluate, validate_image
from .contract import sections
import secrets

EVAL = Path(__file__).with_name("evaluator.py")
ROOT = EVAL.parent.parent
DEFAULT_METHODS = ("index", "constant")
METHODS = {
    "memoize": "Cache exact scan results per distinct query; reduce work on repeated queries.",
    "index": "Precompute an exact summary; reduce inspections including build.",
    "constant": "A constant answer eliminates inspections; test correctness first.",
}


class CapacityBusy(ValueError):
    """An existing reservation holds the target slot."""


def pack(x):
    return json.dumps(x, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(b):
    return hashlib.sha256(b).hexdigest()


def revision():
    return subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True
    ).strip()


class Lab:
    def __init__(self, home):
        self.home = Path(home).resolve()
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = sqlite3.connect(
            self.home / "lab.sqlite", isolation_level=None, timeout=10
        )
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1, 2):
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
        CREATE TABLE IF NOT EXISTS holdouts(c TEXT PRIMARY KEY, seeds TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS priorities(c TEXT PRIMARY KEY, first_method TEXT NOT NULL);
        PRAGMA user_version=2;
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
        self.db.execute(
            "INSERT INTO events(c,ts,kind,body) VALUES(?,?,?,?)",
            (c, time.time(), kind, pack(body)),
        )

    def blob(self, data):
        h = digest(data)
        self.db.execute("INSERT OR IGNORE INTO blobs VALUES(?,?)", (h, data))
        return h

    def read(self, h):
        row = self.db.execute("SELECT data FROM blobs WHERE hash=?", (h,)).fetchone()
        if not row or digest(row[0]) != h:
            raise ValueError("missing or corrupt artifact")
        return row[0]

    def campaign(self, c):
        row = self.db.execute("SELECT * FROM campaigns WHERE id=?", (c,)).fetchone()
        if not row:
            raise ValueError("unknown campaign")
        return dict(row)

    def manifest(self, c):
        row = self.campaign(c)
        return json.loads(
            self.db.execute(
                "SELECT body FROM manifests WHERE c=? AND v=?", (c, row["version"])
            ).fetchone()[0]
        )

    def create(self, brief, task):
        if not 0 < len(brief) <= 65536 or not brief.decode().strip():
            raise ValueError("expected a nonempty Markdown brief up to 64 KiB")
        if task not in ("unassigned", "lookup", "count", "signal"):
            raise ValueError("unknown fixture")
        c = uuid.uuid4().hex[:16]
        m = dict(
            schema=1,
            question=brief.decode().strip().splitlines()[0].lstrip("# "),
            brief_sha256=digest(brief),
            research_sections=sections(brief.decode()),
            capability_sha256=digest((ROOT / "arc_lab/capabilities.json").read_bytes()),
            task=task,
            assumptions=["Synthetic CPU diagnostic only"],
            unresolved=["Operator selects a suitable evaluator and allowance"],
            baseline="scan",
            objective="minimize inspections including preprocessing",
            gate="exact answers on every case; fewer inspections on every repetition",
            hypotheses={name: METHODS[name] for name in DEFAULT_METHODS},
            seeds=[19, 47, 83],
            dataset="synthetic-v1",
            evaluator=digest(EVAL.read_bytes()),
            source=revision(),
            target="local",
            max_trials=0,
            network=[],
            sessions=0,
            concurrency=1,
            timeout_seconds=4,
            scope="bounded synthetic CPU fixture",
            non_goals=["external systems", "untrusted code"],
            roles={"planner": "deterministic enum", "evaluator": "trusted subprocess"},
            inputs="seeded synthetic integers; no external inputs",
            protected=["reference answers", "evaluator"],
            write_policy="controller-only SQLite and candidate Git snapshots",
            holdout="public smoke seeds only",
            deliverables=[
                "raw paired measurements",
                "accepted and negative evidence",
                "portable bundle",
            ],
            milestones=[
                "register baseline and candidates",
                "measure exactness and work",
                "record decisions",
            ],
            stop_rules=[
                "quota spent",
                "all candidates tested",
                "ambiguous completion",
                "operator stop",
            ],
            permissions={"gpu": False, "remote_shell": False, "external_spend": 0},
        )
        with self.tx():
            self.blob(brief)
            self.blob(EVAL.read_bytes())
            self.db.execute(
                "INSERT INTO campaigns VALUES(?,?,'draft',1,NULL,NULL)",
                (c, m["brief_sha256"]),
            )
            self.db.execute("INSERT INTO manifests VALUES(?,1,?)", (c, pack(m)))
            self.event(c, "import", {"brief": m["brief_sha256"]})
        return c

    def configure(
        self,
        c,
        task,
        trials,
        target,
        image=None,
        planner=None,
        candidates=None,
        evaluator_contract=None,
    ):
        choices = list(DEFAULT_METHODS if candidates is None else candidates)
        if (
            not choices
            or any(x not in METHODS for x in choices)
            or len(set(choices)) != len(choices)
        ):
            raise ValueError("choose a nonempty list of distinct registered candidates")
        if planner is not None:
            from .sessions import command

            limit = planner.get("token_limit")
            if limit is not None and (type(limit) is not int or limit < 0):
                raise ValueError("token limit must be a nonnegative integer")
            command(planner["model"], planner["effort"], "answer.schema.json")
            if not 1 <= planner["seconds"] <= 60:
                raise ValueError("planner timeout must be 1–60 seconds")
        if image is not None:
            validate_image(image)
        if (
            task not in ("lookup", "count", "signal")
            or type(trials) != int
            or not 1 <= trials <= 8
            or target not in ("local", "mock")
        ):
            raise ValueError("unsupported allowance, evaluator or target")
        with self.tx():
            row = self.campaign(c)
            if self.db.execute("SELECT 1 FROM jobs WHERE c=?", (c,)).fetchone():
                raise ValueError(
                    "fork a new campaign to amend a contract after dispatch"
                )
            m = self.manifest(c)
            m.update(
                task=task,
                max_trials=trials,
                target=target,
                unresolved=[],
                container_image=image,
                candidates=choices,
                hypotheses={name: METHODS[name] for name in choices},
                promotion_rule="lowest total development inspections among candidates passing both gates; ties keep incumbent",
                planner=planner,
                sessions=int(planner is not None),
                holdout="three controller-selected confirmation seeds, used once on development gate success",
            )
            if evaluator_contract:
                m["evaluation_contract"] = evaluator_contract
                m["seeds"] = evaluator_contract["seeds"]
            self.db.execute(
                "INSERT OR IGNORE INTO holdouts VALUES(?,?)",
                (c, pack([secrets.randbelow(2**31) for _ in range(3)])),
            )
            v = row["version"] + 1
            self.db.execute("INSERT INTO manifests VALUES(?,?,?)", (c, v, pack(m)))
            self.db.execute(
                "UPDATE campaigns SET version=?,approved=NULL,state='draft' WHERE id=?",
                (v, c),
            )
            self.event(c, "proposal", {"version": v})
        return m

    def verify(self, c):
        m = self.manifest(c)
        self.read(m["brief_sha256"])
        if m.get("capability_sha256") != digest(
            (ROOT / "arc_lab/capabilities.json").read_bytes()
        ):
            raise ValueError(
                "capability declaration changed; import and approve a new campaign"
            )
        if self.read(m["evaluator"]) != EVAL.read_bytes() or m["source"] != revision():
            raise ValueError("source/evaluator changed; use pinned checkout")
        if m["unresolved"] or not m["max_trials"]:
            raise ValueError(
                "choose a synthetic fixture and explicit allowance with configure"
            )
        return digest(pack(m).encode())

    def action(self, c, verb, note=""):
        transitions = {
            "approve": ({"draft"}, "ready"),
            "pause": ({"ready", "running"}, "paused"),
            "resume": ({"paused"}, "ready"),
            "start": ({"ready"}, "running"),
            "stop": ({"ready", "paused", "running", "blocked"}, "stopped"),
        }
        with self.tx():
            row = self.campaign(c)
            if verb == "steer":
                if not 0 < len(note.encode()) <= 4096:
                    raise ValueError("invalid steering note")
                self.event(c, verb, {"note": note})
                if row["state"] in ("ready", "running"):
                    self.db.execute(
                        "UPDATE campaigns SET state='paused' WHERE id=?", (c,)
                    )
                return
            allowed, state = transitions[verb]
            if row["state"] not in allowed:
                raise ValueError("invalid transition")
            if verb == "stop":
                self.db.execute(
                    "UPDATE jobs SET state='cancelled',reason='operator stop' WHERE c=? AND state='queued'",
                    (c,),
                )
            if verb == "approve":
                h = self.verify(c)
                if note != h:
                    raise ValueError("approval must match reviewed manifest digest")
                self.db.execute("UPDATE campaigns SET approved=? WHERE id=?", (h, c))
            self.db.execute("UPDATE campaigns SET state=? WHERE id=?", (state, c))
            self.event(
                c,
                verb,
                {"state": state, "approval": note if verb == "approve" else None},
            )

    def quote(self, c, method, target):
        m = self.manifest(c)
        row = self.campaign(c)
        if method not in m["hypotheses"] or target != m["target"]:
            raise ValueError("capability denied")
        if row["state"] not in ("ready", "running") or row["approved"] != self.verify(
            c
        ):
            raise ValueError("dispatch disabled")
        count = self.db.execute("SELECT count(*) FROM jobs WHERE c=?", (c,)).fetchone()[
            0
        ]
        if count >= m["max_trials"]:
            raise ValueError("trial quota exhausted")
        if self.db.execute(
            "SELECT 1 FROM jobs WHERE state IN ('queued','evaluating','blocked') AND (target=? OR c=?)",
            (target, c),
        ).fetchone():
            raise CapacityBusy("capacity reserved")
        return {
            "trial_units": 1,
            "per_process_timeout_seconds": m["timeout_seconds"],
            "max_evaluations": 2,
            "target": target,
        }

    def submit(self, c, method, target):
        with self.tx():
            row = self.campaign(c)
            m = self.manifest(c)
            key = digest(
                pack(
                    [
                        c,
                        row["version"],
                        row["approved"],
                        method,
                        target,
                        m["seeds"],
                        platform.machine(),
                    ]
                ).encode()
            )
            if self.db.execute("SELECT 1 FROM jobs WHERE id=?", (key,)).fetchone():
                return key
            self.quote(c, method, target)
            self.db.execute(
                "INSERT INTO jobs VALUES(?,?,?,?,?,'queued',?,NULL,NULL,NULL)",
                (key, c, row["version"], method, target, time.time()),
            )
            self.event(
                c,
                "reserved",
                {"job": key, "hypothesis": method, "prediction": METHODS[method]},
            )
            return key

    def job(self, j):
        row = self.db.execute("SELECT * FROM jobs WHERE id=?", (j,)).fetchone()
        if not row:
            raise ValueError("unknown job")
        return dict(row)

    def cancel(self, j):
        with self.tx():
            row = self.job(j)
            if row["state"] != "queued":
                raise ValueError(
                    "only queued jobs can be cancelled; active tests drain"
                )
            self.db.execute("UPDATE jobs SET state='cancelled' WHERE id=?", (j,))
            self.event(row["c"], "cancelled", {"job": j})

    def execute(self, j):
        with self.tx():
            row = self.job(j)
            c = row["c"]
            m = self.manifest(c)
            if row["state"] != "queued":
                return row
            if self.campaign(c)["state"] not in ("ready", "running"):
                raise ValueError("dispatch disabled")
            if self.verify(c) != self.campaign(c)["approved"]:
                raise ValueError("approval no longer matches the contract")
            self.db.execute(
                "UPDATE jobs SET state='evaluating',lease=? WHERE id=?",
                (time.time() + 45, j),
            )
            self.event(c, "evaluating", {"job": j})
        try:
            plan = {"task": m["task"], "candidate": row["method"], "seeds": m["seeds"]}
            candidate_commit = checkpoint(self.home, c, j, plan)
            with tempfile.TemporaryDirectory() as tmp:
                evaluator = Path(tmp) / "eval.py"
                evaluator.write_bytes(self.read(m["evaluator"]))
                raw, elapsed = evaluate(
                    evaluator, plan, m["timeout_seconds"], m.get("container_image")
                )

                def passed(data):
                    controls = data["scan"]
                    candidates = data[row["method"]]
                    return len(controls) == 3 and all(
                        x["errors"] == 0
                        and y["errors"] == 0
                        and x["seed"] == y["seed"]
                        and x["cases"] == y["cases"]
                        and y["inspections"] < x["inspections"]
                        for x, y in zip(controls, candidates, strict=True)
                    )

                accepted = passed(raw)
                confirmation = None
                if accepted:
                    saved = self.db.execute(
                        "SELECT seeds FROM holdouts WHERE c=?", (c,)
                    ).fetchone()
                    if not saved:
                        raise ValueError("missing registered confirmation seeds")
                    confirmation, duration = evaluate(
                        evaluator,
                        {**plan, "seeds": json.loads(saved[0])},
                        m["timeout_seconds"],
                        m.get("container_image"),
                    )
                    elapsed += duration
                    accepted = passed(confirmation)
            with self.tx():
                if self.job(j)["state"] != "evaluating":
                    raise ValueError("lease reconciled")
                artifact = self.blob(
                    pack(
                        {
                            "plan": plan,
                            "raw": raw,
                            "confirmation": confirmation,
                            "evaluator_seconds": elapsed,
                            "platform": platform.platform(),
                            "python": platform.python_version(),
                            "source": m["source"],
                            "candidate_commit": candidate_commit,
                        }
                    ).encode()
                )
                decision = "accepted" if accepted else "rejected"
                self.db.execute(
                    "UPDATE jobs SET state='completed',artifact=?,reason=? WHERE id=?",
                    (artifact, decision, j),
                )
                incumbent = self.campaign(c)["incumbent"]
                promote = accepted
                if accepted and incumbent:
                    previous = self.job(incumbent)
                    evidence = json.loads(self.read(previous["artifact"]))
                    prior_work = sum(
                        x["inspections"] for x in evidence["raw"][previous["method"]]
                    )
                    promote = (
                        sum(x["inspections"] for x in raw[row["method"]]) < prior_work
                    )
                if promote:
                    self.db.execute(
                        "UPDATE campaigns SET incumbent=? WHERE id=?", (j, c)
                    )
                self.event(
                    c,
                    decision,
                    {
                        "job": j,
                        "evidence": artifact,
                        "promoted": promote,
                        "previous_incumbent": incumbent,
                    },
                )
        except Exception as e:
            with self.tx():
                self.db.execute(
                    "UPDATE jobs SET state='failed',reason=? WHERE id=? AND state='evaluating'",
                    (type(e).__name__, j),
                )
                self.db.execute(
                    "UPDATE campaigns SET state='blocked' WHERE id=? AND state IN ('running','ready')",
                    (c,),
                )
                self.event(c, "evaluation_error", {"job": j, "error": type(e).__name__})
            raise
        return self.job(j)

    def recover(self):
        with self.tx():
            for row in self.db.execute(
                "SELECT * FROM jobs WHERE state='evaluating' AND lease<?",
                (time.time(),),
            ).fetchall():
                self.db.execute(
                    "UPDATE jobs SET state='blocked',reason='ambiguous completion' WHERE id=?",
                    (row["id"],),
                )
                self.db.execute(
                    "UPDATE campaigns SET state='blocked' WHERE id=? AND state IN ('ready','running')",
                    (row["c"],),
                )
                self.event(row["c"], "expired_lease", {"job": row["id"]})

    def prioritize(self, c, method):
        with self.tx():
            if method not in self.manifest(c)["hypotheses"]:
                raise ValueError("hypothesis outside campaign scope")
            if self.campaign(c)["state"] not in ("ready", "paused"):
                raise ValueError("pause before steering")
            self.db.execute(
                "INSERT OR REPLACE INTO priorities VALUES(?,?)", (c, method)
            )
            self.event(c, "priority", {"first": method})

    def run(self, c, once=False):
        self.recover()
        priority = self.db.execute(
            "SELECT first_method FROM priorities WHERE c=?", (c,)
        ).fetchone()
        queued = self.db.execute(
            "SELECT method FROM jobs WHERE c=? AND state='queued'", (c,)
        ).fetchone()
        order = sorted(
            self.manifest(c).get("candidates", DEFAULT_METHODS),
            key=lambda x: (
                bool(queued and x != queued[0]),
                bool(priority and x != priority[0]),
            ),
        )
        for method in order:
            if self.campaign(c)["state"] not in ("running", "ready"):
                break
            existing = self.db.execute(
                "SELECT id,state FROM jobs WHERE c=? AND method=?", (c, method)
            ).fetchone()
            if existing and existing["state"] != "queued":
                if existing["state"] in ("completed", "cancelled"):
                    continue
                break
            if (
                not existing
                and len(self.report(c)["jobs"]) >= self.manifest(c)["max_trials"]
            ):
                break
            job = self.submit(c, method, self.manifest(c)["target"])
            self.execute(job)
            if once:
                return self.report(c)
        with self.tx():
            jobs = self.report(c)["jobs"]
            if (
                self.campaign(c)["state"] in ("running", "ready")
                and jobs
                and all(j["state"] in ("completed", "cancelled") for j in jobs)
            ):
                self.db.execute(
                    "UPDATE campaigns SET state='completed' WHERE id=?", (c,)
                )
                self.event(c, "finished", {"trials": len(jobs)})
        return self.report(c)

    def schedule_once(self):
        self.recover()
        # One trusted controller may service many campaigns; approvals alone never start them.
        for (c,) in self.db.execute(
            "SELECT id FROM campaigns WHERE state='running' ORDER BY id"
        ).fetchall():
            try:
                self.run(c, once=True)
            except CapacityBusy:
                continue
            except (ValueError, OSError, subprocess.SubprocessError) as exc:
                with self.tx():
                    if self.campaign(c)["state"] == "running":
                        self.db.execute(
                            "UPDATE campaigns SET state='blocked' WHERE id=?", (c,)
                        )
                        self.event(c, "blocked", {"reason": str(exc)[:200]})

    def report(self, c):
        row = self.campaign(c)
        jobs = [
            dict(x)
            for x in self.db.execute(
                "SELECT * FROM jobs WHERE c=? ORDER BY created", (c,)
            )
        ]
        events = [
            dict(x)
            for x in self.db.execute("SELECT * FROM events WHERE c=? ORDER BY id", (c,))
        ]
        from .token_usage import counts

        sessions = sum(e["kind"] == "planner_reserved" for e in events)
        # This campaign transport permits exactly one fresh, ephemeral session.
        # Prefer its receipt even if later proposal validation failed; older
        # databases have only the proposal event. Never add the two sources.
        receipts = [json.loads(e["body"]).get("reported_usage") for e in events
                    if e["kind"] == "planner_usage"]
        if not receipts:
            receipts = [json.loads(e["body"]).get("reported_usage") for e in events
                        if e["kind"] == "planner_proposal"]
        values = counts(receipts[0]) if len(receipts) == 1 else None
        m = self.manifest(c)
        return {
            **row,
            "manifest": m,
            "jobs": jobs,
            "timeline": events,
            "usage": {
                "reserved": sum(j["state"] in ("queued", "evaluating") for j in jobs),
                "trial_units_charged": len(jobs),
                "available": m["max_trials"] - len(jobs),
                "codex_sessions": sessions,
                "codex_known_tokens": sum(values) if values else 0,
                "codex_unknown_attempts": sessions - int(values is not None),
                "provider_balance": None,
            },
            "evidence": {
                j["artifact"]: json.loads(self.read(j["artifact"]))
                for j in jobs
                if j["artifact"]
            },
        }
