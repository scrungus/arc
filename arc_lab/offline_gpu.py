"""Operator-installed local diagnostic; only the three-input CLI can select it."""

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time
import uuid

from .core import pack

SOURCE = Path(__file__).resolve().parents[1] / "runner/cuda"
BASE = "docker.io/library/debian@sha256:311f7a192fd9a92b165a86b32fa3aae9005b11849bfb1db2d4fd784559ee464f"
VERSION = "cuda-words@1"
SLOT = "arc-local-gpu0-fixed"
NODES = ["/dev/nvidia0", "/dev/nvidiactl", "/dev/nvidia-uvm"]


def command(args, timeout=10):
    try:
        return (
            subprocess.run(args, capture_output=True, check=True, timeout=timeout)
            .stdout.decode()
            .strip()
        )
    except (subprocess.SubprocessError, OSError) as exc:
        raise RuntimeError(
            f"{Path(args[0]).name} {args[1]} failed ({type(exc).__name__})"
        ) from exc


def contract():
    h = hashlib.sha256()
    for path in [
        Path(__file__),
        SOURCE / "Containerfile",
        SOURCE / "entrypoint",
        SOURCE / "words.c",
    ]:
        h.update(path.read_bytes())
    return h.hexdigest()


def tables(lab):
    lab.db.execute(
        "CREATE TABLE IF NOT EXISTS offline_gpu_profile (id INTEGER PRIMARY KEY CHECK(id=1), image TEXT, contract TEXT, allowance INTEGER)"
    )
    lab.db.execute(
        "CREATE TABLE IF NOT EXISTS offline_gpu_runs (id TEXT PRIMARY KEY, prompt TEXT, state TEXT, image TEXT, contract TEXT, started REAL, finished REAL, artifact TEXT)"
    )


def cdi():
    import yaml

    docs = [
        yaml.safe_load(p.read_text())
        for directory in ("/etc/cdi", "/var/run/cdi")
        for p in Path(directory).glob("*")
        if p.suffix in (".json", ".yaml", ".yml")
    ]
    matches = [
        d for d in docs if isinstance(d, dict) and d.get("kind") == "nvidia.com/gpu"
    ]
    if len(matches) != 1:
        raise ValueError("expected one vendor GPU specification")
    spec = matches[0]
    devices = [v for v in spec["devices"] if v["name"] == "0"]
    if len(devices) != 1:
        raise ValueError("expected one GPU 0")
    edits = [spec["containerEdits"], devices[0]["containerEdits"]]
    nodes = {n["path"] for e in edits for n in e.get("deviceNodes", [])}
    if not set(NODES) <= nodes or not all(
        stat.S_ISCHR(os.stat(n).st_mode) for n in NODES
    ):
        raise ValueError("standard compute nodes unavailable")
    libs = [
        m["hostPath"]
        for e in edits
        for m in e.get("mounts", [])
        if re.fullmatch(
            r"/usr/lib/x86_64-linux-gnu/libcuda\.so\.[0-9.]+", m["hostPath"]
        )
        and "ro" in m.get("options", [])
    ]
    if (
        len(libs) != 1
        or not Path(libs[0]).is_file()
        or Path(libs[0]).resolve() != Path(libs[0])
    ):
        raise ValueError("expected one read-only versioned CUDA driver")
    return {
        "cdiVersion": "0.5.0",
        "kind": "arc.local/compute",
        "devices": [
            {
                "name": "0",
                "containerEdits": {
                    "deviceNodes": [{"path": n, "permissions": "rw"} for n in NODES],
                    "mounts": [
                        {
                            "hostPath": libs[0],
                            "containerPath": "/opt/arc/libcuda.so.1",
                            "options": ["ro", "bind", "nosuid", "nodev"],
                        }
                    ],
                },
            }
        ],
    }


def runtime():
    if command(["podman", "info", "--format", "{{.Host.Security.Rootless}}"]) != "true":
        raise ValueError("rootless Podman required")


def exists(name):
    rc = subprocess.run(
        ["podman", "container", "exists", name], timeout=8, check=False
    ).returncode
    if rc not in (0, 1):
        raise RuntimeError("cannot verify ARC GPU lease")
    return rc == 0


def execute(image, mode):
    from fcntl import flock, LOCK_EX, LOCK_NB

    if mode not in ("verify", "measure") or not re.fullmatch(
        r"sha256:[a-f0-9]{64}", image
    ):
        raise ValueError("invalid fixed GPU invocation")
    runtime()
    private = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    if private.stat().st_uid != os.getuid() or private.stat().st_mode & 0o077:
        raise ValueError("private user runtime directory required")
    with (
        (private / "arc-local-gpu0.lock").open("a") as lock,
        tempfile.TemporaryDirectory(dir=private) as tmp,
    ):
        flock(lock, LOCK_EX | LOCK_NB)
        if exists(SLOT):
            raise ValueError("prior ARC container still holds GPU slot")
        if (
            mode == "measure"
            and command(
                [
                    "nvidia-smi",
                    "-i",
                    "0",
                    "--query-gpu=utilization.gpu",
                    "--format=csv,noheader,nounits",
                ]
            )
            != "0"
        ):
            raise ValueError("GPU is busy")
        root = Path(tmp)
        for sub in ("cdi", "hooks"):
            (root / sub).mkdir()
        (root / "cdi/compute.json").write_text(json.dumps(cdi()))
        args = [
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
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--user=65532:65532",
            "--pids-limit=24",
            "--cpus=0.25",
            "--memory=192m",
            "--memory-swap=192m",
            "--timeout=20",
            "--ulimit",
            "fsize=4096:4096",
            "--log-driver=none",
            image,
            mode,
        ]
        try:
            result = command(args, timeout=30)
            if len(result.encode()) > 4096:
                raise ValueError("GPU artifact exceeded limit")
        finally:
            if (root / "cid").is_file():
                cid = (root / "cid").read_text().strip()
                if not re.fullmatch(r"[0-9a-f]{64}", cid):
                    raise RuntimeError("unverified container identity")
                command(["podman", "rm", "--ignore", "-f", cid])
            if exists(SLOT):
                raise RuntimeError("cleanup unverified: GPU slot blocked")
        return result


def setup(lab, allowance):
    if not 1 <= allowance <= 100:
        raise ValueError("expected 1–100 authorized jobs")
    tables(lab)
    row = lab.db.execute(
        "SELECT image,contract,allowance FROM offline_gpu_profile"
    ).fetchone()
    if row:
        if (row[1], row[2]) != (contract(), allowance):
            raise ValueError("existing approval differs")
        image = row[0]
    else:
        runtime()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build = root / "build"
            build.mkdir()
            (root / "anon").write_text("{}")
            command(["podman", "pull", "--authfile", str(root / "anon"), BASE], 90)
            command(
                [
                    "cc",
                    "-O2",
                    "-o",
                    str(build / "words"),
                    str(SOURCE / "words.c"),
                    "-ldl",
                ],
                30,
            )
            for name in ("Containerfile", "entrypoint"):
                (build / name).write_bytes((SOURCE / name).read_bytes())
            command(
                [
                    "podman",
                    "build",
                    "--network=none",
                    "--pull=never",
                    "--http-proxy=false",
                    "--force-rm",
                    "--iidfile",
                    str(root / "id"),
                    str(build),
                ],
                90,
            )
            image = (root / "id").read_text().strip()
    if execute(image, "verify") != "isolated":
        raise ValueError("isolation probe failed")
    with lab.tx():
        lab.db.execute(
            "INSERT OR IGNORE INTO offline_gpu_profile VALUES(1,?,?,?)",
            (image, contract(), allowance),
        )
        actual = lab.db.execute(
            "SELECT image,contract,allowance FROM offline_gpu_profile"
        ).fetchone()
        if tuple(actual) != (image, contract(), allowance):
            raise ValueError("concurrent profile setup differs")
    return {
        "environment": "local-gpu",
        "evaluator": VERSION,
        "allowance": allowance,
        "image": image,
    }


def evaluate(raw):
    lines = raw.splitlines()
    if (
        len(lines) != 2
        or not re.fullmatch(r"[A-Za-z0-9 ()._-]{1,127}", lines[0])
        or lines[1].split() != ["7"] * 64
    ):
        raise ValueError("independent CUDA readback gate failed")
    return {"device": lines[0], "words": 64, "checksum": 448}


def job(lab, prompt, evaluator):
    if evaluator != VERSION or not prompt.strip() or len(prompt.encode()) > 65536:
        raise ValueError("expected a bounded prompt and cuda-words@1")
    tables(lab)
    attempt = uuid.uuid4().hex
    with lab.tx():
        row = lab.db.execute(
            "SELECT image,contract,allowance FROM offline_gpu_profile"
        ).fetchone()
        if not row or row[1] != contract():
            raise ValueError(
                "operator approval required for current local GPU contract"
            )
        if lab.db.execute(
            "SELECT 1 FROM offline_gpu_runs WHERE state='running'"
        ).fetchone():
            raise ValueError("prior GPU attempt unresolved")
        if (
            lab.db.execute("SELECT count(*) FROM offline_gpu_runs").fetchone()[0]
            >= row[2]
        ):
            raise ValueError("local GPU allowance exhausted")
        lab.db.execute(
            "INSERT INTO offline_gpu_runs VALUES(?,?,'running',?,?,?,NULL,NULL)",
            (attempt, prompt, row[0], row[1], time.time()),
        )
    evidence = {
        "attempt": attempt,
        "evaluator": VERSION,
        "contract": row[1],
        "image": row[0],
    }
    try:
        evidence["raw"] = execute(row[0], "measure")
        evidence["metrics"] = evaluate(evidence["raw"])
        state = "completed"
    except Exception as exc:
        state = "failed"
        evidence["failure"] = str(exc)[:512]
    with lab.tx():
        artifact = lab.blob(pack(evidence).encode())
        lab.db.execute(
            "UPDATE offline_gpu_runs SET state=?,artifact=?,finished=? WHERE id=?",
            (state, artifact, time.time(), attempt),
        )
    if state == "failed":
        raise ValueError(
            f"local GPU attempt {attempt}: {evidence['failure']} (artifact {artifact})"
        )
    return {
        **evidence["metrics"],
        "attempt": attempt,
        "state": state,
        "artifact": artifact,
    }
