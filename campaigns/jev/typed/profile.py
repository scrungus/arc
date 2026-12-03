"""One offline, CPU-only Ollaya decision protocol trial."""

import hashlib
import json
import subprocess
import tempfile
from pathlib import Path
from .prepare import ARCHIVE, MANIFEST, hashfile

ENVIRONMENT = "jev-typed-cpu"
VERSION = "decima-decisions@1"
HERE = Path(__file__).resolve().parent


def verify(root):
    manifest = root / "models/manifests/ollaya.dev/library/decima/small"
    if hashfile(manifest) != MANIFEST or hashfile(root / "runtime.tar.zst") != ARCHIVE:
        raise ValueError("runtime or manifest mismatch")
    spec = json.loads(manifest.read_bytes())
    for desc in [spec["config"], *spec["layers"]]:
        pin = desc["digest"][7:]
        p = root / "models/blobs" / ("sha256-" + pin)
        if p.stat().st_size != desc["size"] or hashfile(p) != pin:
            raise ValueError("model layer mismatch")


def authority():
    return {p.name: hashfile(p) for p in HERE.glob("*.py")}


def setup(lab, jobs, art):
    if jobs != 1:
        raise ValueError("one typed admission required")
    art = art.resolve()
    verify(art)
    lab.db.execute(
        "CREATE TABLE IF NOT EXISTS typed_pilot(id INTEGER PRIMARY KEY CHECK(id=1),manifest TEXT,state TEXT,evidence TEXT)"
    )
    pin = lab.blob(
        json.dumps(
            {
                "root": str(art),
                "runtime": ARCHIVE,
                "model": MANIFEST,
                "authority": authority(),
                "wall_seconds": 150,
                "jobs": 1,
                "gpu": False,
            },
            sort_keys=True,
        ).encode()
    )
    with lab.tx():
        lab.db.execute(
            "INSERT OR IGNORE INTO typed_pilot VALUES(1,?,'approved',NULL)", (pin,)
        )
        if lab.db.execute("SELECT manifest FROM typed_pilot").fetchone()[0] != pin:
            raise ValueError("approval differs")
    return {"manifest": pin, "evaluator": VERSION}


def job(lab, prompt, evaluator):
    with lab.tx():
        row = lab.db.execute(
            "SELECT manifest FROM typed_pilot WHERE state='approved'"
        ).fetchone()
        if (
            not row
            or evaluator != VERSION
            or not 0 < len(prompt.strip().encode()) <= 4096
        ):
            raise ValueError("approved fixed slot required")
        cfg = json.loads(lab.read(row[0]))
        root = Path(cfg["root"])
        if cfg["authority"] != authority():
            raise ValueError("authority changed")
        verify(root)
        lab.db.execute("UPDATE typed_pilot SET state='running'")
    result = {"prompt": prompt, "manifest": row[0]}
    try:
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(
                [
                    "tar",
                    "--zstd",
                    "--no-same-owner",
                    "-xf",
                    root / "runtime.tar.zst",
                    "-C",
                    tmp,
                ],
                check=True,
                timeout=20,
            )
            args = [
                "bwrap",
                "--die-with-parent",
                "--new-session",
                "--unshare-all",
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
            ]
            args += [
                "--tmpfs",
                "/tmp",
                "--ro-bind",
                tmp,
                "/opt/runtime",
                "--ro-bind",
                root / "models",
                "/models",
                "--ro-bind",
                HERE / "trial.py",
                "/trial.py",
                "--chdir",
                "/tmp",
            ]
            for k, v in {
                "PATH": "/usr/bin",
                "HOME": "/tmp",
                "OLLAYA_HOST": "127.0.0.1:11435",
                "OLLAYA_MODELS": "/models",
                "OLLAYA_DEVICE": "cpu",
                "ARC_MODEL_DIGEST": MANIFEST,
                "OMP_NUM_THREADS": "2",
                "RAYON_NUM_THREADS": "2",
            }.items():
                args += ["--setenv", k, v]
            args += [
                "/usr/bin/prlimit",
                "--cpu=120",
                "--fsize=1048576",
                "--",
                "/usr/bin/python3",
                "-I",
                "/trial.py",
            ]
            p = subprocess.run(args, capture_output=True, timeout=150)
            if p.returncode:
                raise RuntimeError(p.stderr.decode(errors="replace")[-1500:])
            result["raw"] = json.loads(p.stdout)
            state = "completed"
    except Exception as exc:
        result["failure"] = str(exc)
        state = "failed"
    evidence = lab.blob(json.dumps(result, sort_keys=True).encode())
    lab.db.execute("UPDATE typed_pilot SET state=?,evidence=?", (state, evidence))
    if state == "failed":
        raise RuntimeError(result["failure"] + "; evidence " + evidence)
    return {"state": state, "evidence": evidence}
