"""One reviewed, private-brief-bound synthetic CPU admission per ARC home."""

import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import sys

ROOT = Path(__file__).resolve().parent
ENVIRONMENT = "jev-cpu"
VERSION = "exact-cache@1"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def authority():
    return {
        name: digest((ROOT / name).read_bytes())
        for name in ("oracle.py", "candidate.py", "evaluate.py", "profile.py")
    }


def table(lab):
    lab.db.execute(
        "CREATE TABLE IF NOT EXISTS jev_pilot (id INTEGER PRIMARY KEY CHECK(id=1), manifest TEXT NOT NULL, state TEXT NOT NULL, evidence TEXT)"
    )


def setup(lab, jobs, brief):
    if jobs != 1 or brief is None:
        raise ValueError(
            "one CPU admission and a local private Markdown brief are required"
        )
    raw = brief.read_bytes()
    if not 0 < len(raw) <= 131072 or not raw.decode().strip():
        raise ValueError("invalid brief")
    manifest = {
        "version": 1,
        "brief_sha256": lab.blob(raw),
        "hypothesis": "Exact reuse preserves every typed decision",
        "data": "synthetic ordered prefix pairs v1",
        "baseline": "uncached deterministic scorer",
        "gate": VERSION,
        "scope": "exact memoisation; model quality and speculative warming deferred",
        "authority": authority(),
        "jobs": 1,
        "wall_seconds": 20,
        "gpu_seconds": 0,
        "network": False,
        "model_sessions": 0,
    }
    table(lab)
    pin = lab.blob(json.dumps(manifest, sort_keys=True).encode())
    with lab.tx():
        lab.db.execute(
            "INSERT OR IGNORE INTO jev_pilot VALUES(1,?,'approved',NULL)", (pin,)
        )
        if lab.db.execute("SELECT manifest FROM jev_pilot").fetchone()[0] != pin:
            raise ValueError("approval differs; use a separate ARC home")
    return {"manifest": pin, "environment": ENVIRONMENT, "evaluator": VERSION}


def job(lab, prompt, evaluator):
    table(lab)
    with lab.tx():
        row = lab.db.execute("SELECT manifest,state FROM jev_pilot").fetchone()
        if (
            not row
            or row[1] != "approved"
            or evaluator != VERSION
            or not 0 < len(prompt.strip().encode()) <= 4096
        ):
            raise ValueError("expected approved unused exact-cache slot")
        manifest = json.loads(lab.read(row[0]))
        if (
            authority() != manifest["authority"]
            or digest(lab.read(manifest["brief_sha256"])) != manifest["brief_sha256"]
        ):
            raise ValueError("approved inputs changed")
        lab.db.execute("UPDATE jev_pilot SET state='running'")
    try:
        with tempfile.TemporaryDirectory() as work:
            args = [
                "bwrap",
                "--unshare-all",
                "--die-with-parent",
                "--new-session",
                "--clearenv",
                "--ro-bind",
                "/usr",
                "/usr",
                "--symlink",
                "usr/bin",
                "/bin",
                "--symlink",
                "usr/lib",
                "/lib",
                "--symlink",
                "usr/lib64",
                "/lib64",
                "--dev",
                "/dev",
                "--proc",
                "/proc",
                "--ro-bind",
                str(ROOT),
                "/profile",
                "--bind",
                work,
                "/trial",
                "--chdir",
                "/trial",
                "/usr/bin/prlimit",
                "--cpu=5",
                "--as=268435456",
                "--fsize=2097152",
                "--",
                "/usr/bin/python3",
                "-I",
                "/profile/evaluate.py",
                "/profile/candidate.py",
            ]
            p = subprocess.run(args, timeout=20, capture_output=True)
            if p.returncode:
                raise ValueError(
                    "isolated evaluator failed: " + p.stderr.decode()[-300:]
                )
            result = json.loads(p.stdout)
            if result["gate"] != VERSION or len(result["trace"]) != 13:
                raise ValueError("missing evidence")
            artifact = lab.blob((Path(work) / "relations.sqlite").read_bytes())
        evidence = lab.blob(
            json.dumps(
                {
                    "manifest": row[0],
                    "prompt": prompt,
                    "database": artifact,
                    "result": result,
                },
                sort_keys=True,
            ).encode()
        )
    except BaseException:
        lab.db.execute("UPDATE jev_pilot SET state='failed'")
        raise
    lab.db.execute("UPDATE jev_pilot SET state='completed',evidence=?", (evidence,))
    return {
        "state": "completed",
        "evidence": evidence,
        "manifest": row[0],
        "requests": result["requests"],
        "calls": [r["scorer_calls"] for r in result["trace"]],
    }
