"""One fixed CUDA inference pilot gated on the completed exact-cache smoke."""

import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

from arc_lab import offline_gpu as runtime
from .build import build, sha

ENVIRONMENT = "jev-4070"
VERSION = "scifact-logits@1"
SLOT = "arc-jev-model-pilot"
ROOT = Path(__file__).resolve().parent


def memory():
    fields = runtime.command(
        [
            "nvidia-smi",
            "-i",
            "0",
            "--query-gpu=utilization.gpu,memory.used,memory.total",
            "--format=csv,noheader,nounits",
        ]
    )
    return tuple(map(int, fields.split(",")))


def execute(image):
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        raise ValueError("invalid image pin")
    runtime.runtime()
    directory = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    if directory.stat().st_uid != os.getuid() or directory.stat().st_mode & 0o077:
        raise RuntimeError("private runtime required")
    with (
        (directory / "arc-local-gpu0.lock").open("a") as lock,
        tempfile.TemporaryDirectory(dir=directory) as temp,
    ):
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        util, used, total = memory()
        if (
            util
            or used > 512
            or total < 11000
            or runtime.exists(runtime.SLOT)
            or runtime.exists(SLOT)
        ):
            raise ValueError("GPU busy or capacity unavailable")
        root = Path(temp)
        for sub in ("cdi", "hooks"):
            (root / sub).mkdir()
        (root / "cdi/pilot.json").write_text(json.dumps(runtime.cdi()))
        cmd = [
            "podman",
            "--cdi-spec-dir",
            str(root / "cdi"),
            "run",
            "--cidfile",
            str(root / "cid"),
            "--name",
            SLOT,
            "--hooks-dir",
            str(root / "hooks"),
            "--pull=never",
            "--device",
            "arc.local/compute=0",
            "--network=none",
            "--no-hosts",
            "--passwd=false",
            "--http-proxy=false",
            "--read-only",
            "--read-only-tmpfs=false",
            "--cap-drop=all",
            "--security-opt=no-new-privileges",
            "--user=65532:65532",
            "--pids-limit=32",
            "--cpus=2",
            "--memory=2g",
            "--memory-swap=2g",
            "--timeout=240",
            "--ulimit",
            "fsize=65536:65536",
            "--log-driver=none",
            image,
            "measure",
        ]
        start = time.monotonic()
        samples = []
        with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
            process = subprocess.Popen(cmd, stdout=stdout, stderr=stderr)
            try:
                while process.poll() is None:
                    u, m, _ = memory()
                    samples.append([round(time.monotonic() - start, 2), u, m])
                    if m > total - 1536 or time.monotonic() - start > 248:
                        raise RuntimeError("resource pressure or deadline")
                    time.sleep(0.5)
                stderr.seek(0)
                stdout.seek(0)
                if process.returncode:
                    raise RuntimeError(
                        "worker exit "
                        + str(process.returncode)
                        + ": "
                        + stderr.read(16000).decode(errors="replace")[-700:]
                    )
                raw = stdout.read(8193)
                if len(raw) > 8192:
                    raise RuntimeError("oversized result")
            finally:
                if (root / "cid").exists():
                    cid = (root / "cid").read_text().strip()
                    if not re.fullmatch("[0-9a-f]{64}", cid):
                        raise RuntimeError("invalid container identity")
                    runtime.command(["podman", "rm", "--ignore", "-f", cid])
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=10)
                if runtime.exists(SLOT):
                    raise RuntimeError("cleanup unconfirmed")
        return {
            "raw": json.loads(raw),
            "gpu_samples": samples,
            "wall_seconds": time.monotonic() - start,
        }


def setup(lab, jobs, art, failed_evidence=None):
    if jobs != 1 or art is None:
        raise ValueError("requires one attempt and private prepared assets")
    if not lab.db.execute("SELECT 1 FROM jev_pilot WHERE state='completed'").fetchone():
        raise ValueError("CPU gate required")
    lab.db.execute(
        "CREATE TABLE IF NOT EXISTS jev_gpu(id INTEGER PRIMARY KEY CHECK(id=1), contract TEXT, state TEXT, evidence TEXT)"
    )
    previous = lab.db.execute("SELECT contract,state,evidence FROM jev_gpu").fetchone()
    if failed_evidence and (
        not previous or previous[1] != "failed" or failed_evidence != previous[2]
    ):
        raise ValueError("retry requires the exact failed evidence digest")
    if previous and previous[1] != "approved" and not failed_evidence:
        raise ValueError("GPU slot already provisioned")
    art = art.resolve()
    build(art, art / "backend")
    frozen = {
        "build": json.loads((art / "build.json").read_text()),
        "sources": json.loads((art / "sources.json").read_text()),
        "reference": json.loads((art / "pairs.json").read_text()),
        "evaluator": VERSION,
        "gate_abs": 0.002,
        "authority": {p.name: sha(p) for p in ROOT.glob("*.py")},
        "containerfile": sha(ROOT / "Containerfile"),
        "cpu_evidence": lab.db.execute("SELECT evidence FROM jev_pilot").fetchone()[0],
    }
    if previous:
        frozen["prior_manifest"] = previous[0]
        frozen["prior_failure"] = failed_evidence
    pin = lab.blob(json.dumps(frozen, sort_keys=True).encode())
    with lab.tx():
        if previous:
            if not lab.db.execute(
                "UPDATE jev_gpu SET contract=?,state='approved',evidence=NULL WHERE contract=? AND state=? AND evidence IS ?",
                (pin, previous[0], previous[1], previous[2]),
            ).rowcount:
                raise ValueError("approval already consumed")
        else:
            lab.db.execute("INSERT INTO jev_gpu VALUES(1,?,'approved',NULL)", (pin,))
    return {"manifest": pin, "environment": ENVIRONMENT}


def job(lab, prompt, evaluator):
    if evaluator != VERSION or not 0 < len(prompt.strip().encode()) <= 4096:
        raise ValueError("unknown evaluator or empty prompt")
    with lab.tx():
        pin = lab.db.execute(
            "SELECT contract FROM jev_gpu WHERE state='approved'"
        ).fetchone()
        if not pin:
            raise ValueError("one unused GPU slot required")
        frozen = json.loads(lab.read(pin[0]))
        if frozen["authority"] != {p.name: sha(p) for p in ROOT.glob("*.py")}:
            raise ValueError("evaluator changed")
        lab.db.execute("UPDATE jev_gpu SET state='running'")
    result = {"prompt": prompt, "manifest": pin[0]}
    try:
        result.update(execute(frozen["build"]["image"]))
        raw = result["raw"]
        rows = raw["runs"]
        reference = [r["cpu_logit"] for r in frozen["reference"]]
        if (
            raw["device"] != "CUDA"
            or len(reference) != 8
            or [(r["batch"], r["rep"]) for r in rows]
            != [(b, i) for b in (1, 4, 8) for i in range(3)]
        ):
            raise ValueError("invalid sweep")
        errors = [
            abs(x - y)
            for r in rows
            for x, y in zip(r["logits"], reference, strict=True)
        ]
        if not all(math.isfinite(e) and e <= frozen["gate_abs"] for e in errors):
            raise ValueError("logit equivalence failed")
        result["max_abs_error"] = max(errors)
        state = "completed"
    except Exception as exc:
        result["failure"] = str(exc)
        state = "failed"
    evidence = lab.blob(json.dumps(result, sort_keys=True).encode())
    lab.db.execute("UPDATE jev_gpu SET state=?, evidence=?", (state, evidence))
    if state == "failed":
        raise RuntimeError(result["failure"] + "; evidence " + evidence)
    return {
        "state": state,
        "evidence": evidence,
        "wall_seconds": result["wall_seconds"],
        "max_abs_error": result["max_abs_error"],
    }


def retry(lab, jobs, art, failed_evidence):
    return setup(lab, jobs, art, failed_evidence)
