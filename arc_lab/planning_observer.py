"""Provisioner-owned allowlist for the detached Phase 1 observer."""
import hashlib
import json
import stat
import os
from pathlib import Path
from . import planning_observer_run as runner

KIND = "planning-observer-v1"
CAMPAIGN = "67b4ffa4-6489-43b1-abdb-2bc61361d66f"
VERSION = "planning-observer@1"
FILES = {
    "observability_evaluator.py": "8e020e043a6b51d4d9812957a09bcd03e12c99f66b7cb9633dc5fab038b6acc5",
    "independent-controls.json": "323036e6f151ccaf7696366a564015d2ed79800a5498cfca4c1de3f8b88b042c",
    "terminal.json": "121c39021db4ee4249202c7e93da4ea18198b557c5831da0c3711480c73cb966",
}
SPEC = dict(kind=KIND, campaign=CAMPAIGN, version=VERSION, files=FILES,
            worker_operation="f450e9da-650d-4471-a73a-b236df910d54",
            accepted_product="416fb388692f7fe8e14838ff9f29d5387f813498",
            legacy_grade="b869932ae1c350268ea7e0f7ba6575f9f478d2a2cffd915fa0b8a25f8a9831c0",
            runner_sha256="7c7846f691a21da0fc4545dd0ac500d108e88b2e7c2a0b84129a14c10850087e", image=runner.IMAGE,
            reviewed_fixture_runner="b8e9827dd1967b1d29d687947be9a9cca335d9a8c452bca2c80aa6bf6ee3b55e",
            reviewed_fixture_base="ebd516a66ef546cc57150e8b5e71e1381062bdf8ed26a34b8809d8d5da90484f",
            scope="phase1-synthetic-observer", activation="future-only")
def digest(raw):
    return hashlib.sha256(raw).hexdigest()

def check_runner():
    if digest(Path(runner.__file__).read_bytes()) != SPEC["runner_sha256"]:
        raise ValueError("observer runner pin mismatch")

def approve(lab, path, raw, proposal):
    if proposal != SPEC:
        raise ValueError("unreviewed observer scope or pins")
    check_runner()
    with lab.tx():
        for name, pin in FILES.items():
            with os.fdopen(os.open(path.parent/name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    raise ValueError("regular observer artifact required")
                data = stream.read(65537)
            if len(data)>65536 or digest(data)!=pin:
                raise ValueError("observer artifact mismatch: "+name)
            lab.blob(data)
        lab.db.execute("""CREATE TABLE IF NOT EXISTS planning_observer_versions(
            campaign TEXT, version TEXT, manifest TEXT NOT NULL, approved_at TEXT DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(campaign,version))""")
        if lab.db.execute("SELECT 1 FROM planning_observer_versions WHERE campaign=? AND version=?", (CAMPAIGN,VERSION)).fetchone():
            raise ValueError("observer version already registered")
        lab.db.execute("INSERT INTO planning_observer_versions(campaign,version,manifest) VALUES(?,?,?)",
                       (CAMPAIGN,VERSION,lab.blob(raw)))
    return {"campaign":CAMPAIGN,"version":VERSION,"manifest":digest(raw)}

def invoke(lab, campaign, version, *, inspect_only):
    if (campaign,version)!=(CAMPAIGN,VERSION):
        raise ValueError("observer scope mismatch")
    exists=lab.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='planning_observer_versions'").fetchone()
    row=lab.db.execute("SELECT manifest,approved_at FROM planning_observer_versions WHERE campaign=? AND version=?", (campaign,version)).fetchone() if exists else None
    if not row or json.loads(lab.read(row[0]))!=SPEC:
        raise ValueError("missing reviewed observer version")
    check_runner()
    data={name:lab.read(pin) for name,pin in FILES.items()}
    result=dict(campaign=campaign,version=version,manifest=row[0],approved_at=row[1])
    if not inspect_only:
        result["observation"]=runner.run(data["observability_evaluator.py"])
    return result
