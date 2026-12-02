"""Registered one-use directional development gate, with labels outside the daemon."""

import fcntl
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
from ..typed.profile import verify
from ..typed.prepare import MANIFEST, ARCHIVE, hashfile
from .fixture import cases, score, MIN_CORRECT, MIN_TRIPLES
from arc_lab.offline_gpu import NODES

ENVIRONMENT = "jev-gpu"
VERSION = "direction@1"
LAYA_MANIFEST = "c305a9276531a47000bf93559d2c94f1ed6cbb67055c9151084682dad7655e9d"
WINNOW_MANIFEST = "dd4bf88aa50bebb02e7a26fbebed14682befd037e3e89789ee22b9793f82d226"
PACK = "b0aae9ee60769d93990e42e2d06baf29d3fa13a2301604ed717240901c47302a"
HERE = Path(__file__).resolve().parent
TRIAL = HERE.parent / "typed/trial.py"


def contract(art):
    verify(art)
    if hashfile(art / "cuda-check/pack.tar.zst") != PACK:
        raise ValueError("CUDA pack mismatch")
    return {
        "root": str(art),
        "model": MANIFEST,
        "runtime": ARCHIVE,
        "cuda_pack": PACK,
        "jobs": 1,
        "wall_seconds": 120,
        "authority": {p.name: hashfile(p) for p in [*HERE.glob("*.py"), TRIAL]},
        "min_correct": MIN_CORRECT,
        "min_all_three": MIN_TRIPLES,
        "split": "development",
    }


def setup(lab, jobs, art):
    if jobs != 1:
        raise ValueError("one fixed admission required")
    pin = lab.blob(json.dumps(contract(art.resolve()), sort_keys=True).encode())
    lab.db.execute(
        "CREATE TABLE IF NOT EXISTS direction_trial(id INTEGER PRIMARY KEY CHECK(id=1),pin TEXT,state TEXT,evidence TEXT)"
    )
    with lab.tx():
        lab.db.execute(
            "INSERT OR IGNORE INTO direction_trial VALUES(1,?,'approved',NULL)", (pin,)
        )
        if lab.db.execute("SELECT pin FROM direction_trial").fetchone()[0] != pin:
            raise ValueError("different approval")
    return {"manifest": pin, "evaluator": VERSION}


def execute(art, *, winnow=False, laya=False, replay=False, scenario=None, scan=None):
    control = Path(os.environ["XDG_RUNTIME_DIR"])
    if control.stat().st_uid != os.getuid() or control.stat().st_mode & 0o077:
        raise ValueError("private runtime required")
    with (
        tempfile.TemporaryDirectory() as tmp,
        (control / "arc-local-gpu0.lock").open("a") as lock,
    ):
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for archive in (art / "runtime.tar.zst", art / "cuda-check/pack.tar.zst"):
            subprocess.run(
                ["tar", "--zstd", "--no-same-owner", "-xf", archive, "-C", tmp],
                check=True,
                timeout=60,
            )
        usage = subprocess.check_output(
            [
                "nvidia-smi",
                "-i",
                "0",
                "--query-gpu=utilization.gpu,memory.used",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            timeout=5,
        )
        util, used = map(int, usage.strip().split(","))
        if util or used > 512:
            raise ValueError("GPU busy")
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
            "--tmpfs",
            "/tmp",
        ]
        for node in NODES:
            args += ["--dev-bind", node, node]
        for src, dst in [
            (tmp, "/opt/runtime"),
            (art / "models", "/models"),
            (TRIAL, "/code/trial.py"),
            (HERE / "worker.py", "/worker.py"),
        ]:
            args += ["--ro-bind", src, dst]
        if replay:
            cache = Path(tmp) / "cache-files"
            cache.mkdir()
            args += [
                "--bind",
                cache,
                "/cache",
                "--ro-bind",
                HERE / "replay.py",
                "/code/replay.py",
            ]
        for k, v in {
            "PATH": "/usr/bin",
            "HOME": "/tmp",
            "OLLAYA_HOST": "127.0.0.1:11435",
            "OLLAYA_DEVICE": "cuda:0",
            "OLLAYA_MODELS": "/models",
            "OMP_NUM_THREADS": "2",
            "RAYON_NUM_THREADS": "2",
        }.items():
            args += ["--setenv", k, v]
        args += [
            "--chdir",
            "/tmp",
            "/usr/bin/prlimit",
            "--cpu=240" if winnow or laya else "--cpu=100",
            "--fsize=1048576",
            "--",
            "/usr/bin/python3",
            "-I",
            "/worker.py",
        ]
        if winnow or laya:
            args.append("replay" if replay else "laya" if laya else "winnow")
        inputs = [{k: c[k] for k in ("state", "relation")} for c in cases()]
        if scan is not None:
            if (
                not winnow
                or replay
                or len(scan) != 144
                or any(
                    c.get("relation") != "is supported by"
                    or not 0 < len(c["state"].encode()) <= 32768
                    for c in scan
                )
            ):
                raise ValueError("invalid fixed scan")
            inputs = scan
        if scenario is not None:
            if not replay or scenario not in ("rare3", "rare5", "rare8"):
                raise ValueError("unregistered trace")
            inputs = scenario
        if winnow or laya:
            samples = []
            deadline = time.monotonic() + 240
            with subprocess.Popen(
                args,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            ) as child:
                payload = json.dumps(inputs)
                try:
                    while time.monotonic() < deadline:
                        try:
                            stdout, stderr = child.communicate(payload, timeout=1)
                            break
                        except subprocess.TimeoutExpired:
                            payload = None
                            sample = subprocess.check_output(
                                [
                                    "nvidia-smi",
                                    "-i",
                                    "0",
                                    "--query-gpu=memory.used,memory.free,utilization.gpu",
                                    "--format=csv,noheader,nounits",
                                ],
                                text=True,
                                timeout=4,
                            )
                            used, free, util = map(int, sample.strip().split(","))
                            samples.append([used, free, util])
                            if free < 512:
                                raise RuntimeError("GPU memory headroom exhausted")
                    else:
                        raise TimeoutError("Winnow worker deadline")
                finally:
                    if child.poll() is None:
                        child.kill()
                        child.wait(timeout=5)
                if child.returncode:
                    raise RuntimeError(stderr[-900:])
            raw = json.loads(stdout)
            raw["gpu_samples_used_free_mib_util_pct"] = samples
        else:
            proc = subprocess.run(
                args,
                input=json.dumps(inputs),
                capture_output=True,
                text=True,
                timeout=120,
            )
            if proc.returncode:
                raise RuntimeError(proc.stderr[-600:])
            raw = json.loads(proc.stdout)
        ps = raw["ps"]
        if (
            len(ps) != 1
            or ps[0]["digest"]
            != (LAYA_MANIFEST if laya else WINNOW_MANIFEST if winnow else MANIFEST)
            or ps[0]["device"] != "cuda:0"
            or ps[0]["size_vram"] <= 0
        ):
            raise ValueError("CUDA identity unverified")
        return raw


def job(lab, prompt, evaluator):
    with lab.tx():
        row = lab.db.execute(
            "SELECT pin FROM direction_trial WHERE state='approved'"
        ).fetchone()
        if (
            not row
            or evaluator != VERSION
            or not 0 < len(prompt.strip().encode()) <= 4096
        ):
            raise ValueError("unused approved slot required")
        cfg = json.loads(lab.read(row[0]))
        art = Path(cfg["root"])
        if cfg != contract(art):
            raise ValueError("contract changed")
        lab.db.execute("UPDATE direction_trial SET state='running'")
    result = {"manifest": row[0], "prompt": prompt}
    try:
        raw = execute(art)
        result.update(raw=raw, metrics=score(raw["rows"]))
        state = "completed"
    except Exception as exc:
        result["failure"] = str(exc)
        state = "failed"
    pin = lab.blob(json.dumps(result, sort_keys=True).encode())
    lab.db.execute("UPDATE direction_trial SET state=?,evidence=?", (state, pin))
    if state == "failed":
        raise RuntimeError(result["failure"] + "; evidence " + pin)
    return {"evidence": pin, **result["metrics"]}
