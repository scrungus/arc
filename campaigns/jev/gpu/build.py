"""Build the operator-owned local image; no private source directories enter context."""

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
BASE = "docker.io/library/python@sha256:1475c4f5b6bcb7d35e57661d6f5d7429ec4041275633c15f2b49350ac898276d"
REV = "6b0a9f5ee6890facbbe3674fed8002fac2fa918c"
WEIGHTS = "0eac39ee56a3edf98d0beee17fa1bb368a5a1d8c8671b5afd6dd71677f8d8496"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build(art, checkout):
    import yaml

    if subprocess.check_output(
        ["git", "-C", checkout, "rev-parse", "HEAD"], text=True
    ).strip() != REV or subprocess.check_output(
        ["git", "-C", checkout, "status", "--porcelain"]
    ):
        raise ValueError("clean pinned backend required")
    if sha(art / "model.onnx") != WEIGHTS:
        raise ValueError("wrong weights")
    pairs = json.loads((art / "pairs.json").read_text())
    with tempfile.TemporaryDirectory() as tmp:
        ctx = Path(tmp)
        shutil.copytree(
            checkout / "tinygrad",
            ctx / "tinygrad",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        shutil.copy(checkout / "LICENSE", ctx / "tinygrad/LICENSE")
        for f in ["Containerfile", "bench.py"]:
            shutil.copy(ROOT / f, ctx / f)
        shutil.copy(art / "model.onnx", ctx / "model.onnx")
        (ctx / "inputs.json").write_text(json.dumps([p["fields"] for p in pairs]))
        original = (ROOT.parents[2] / "runner/cuda/entrypoint").read_text()
        entry = ctx / "entrypoint"
        entry.write_text(
            original.split('case "$1"')[0]
            + 'case "$1" in\n measure) exec /usr/local/bin/python /opt/arc/bench.py ;;\n *) exit 2 ;;\nesac\n'
        )
        entry.chmod(0o555)
        # Keep CDI unchanged. Copy only the two matched vendor compiler libraries
        # into this local-only image. Never publish or export the image.
        specs = [
            yaml.safe_load(p.read_text()) for p in Path("/var/run/cdi").glob("*.yaml")
        ]
        mounts = next(s for s in specs if s["kind"] == "nvidia.com/gpu")[
            "containerEdits"
        ]["mounts"]
        drivers = {}
        for prefix, alias in [
            ("libnvidia-ptxjitcompiler.so.", "libnvidia-ptxjitcompiler.so.1"),
            ("libnvidia-gpucomp.so.", "libnvidia-gpucomp.so"),
        ]:
            paths = [
                Path(m["hostPath"])
                for m in mounts
                if "ro" in m["options"] and Path(m["hostPath"]).name.startswith(prefix)
            ]
            if len(paths) != 1 or not paths[0].is_file():
                raise ValueError("missing driver compiler library")
            shutil.copy(paths[0], ctx / alias)
            # The driver's internal loader also uses its exact versioned SONAME.
            drivers[alias] = sha(ctx / alias)
            with (ctx / "Containerfile").open("a") as stream:
                stream.write(f"COPY {alias} /opt/arc/{paths[0].name}\n")
        # Normalize only the private build context. Host artifacts keep 0700/0600.
        for path in ctx.rglob("*"):
            if path.is_symlink():
                raise ValueError("unexpected build context symlink")
            path.chmod(0o755 if path.is_dir() or path == entry else 0o644)
        subprocess.run(["podman", "pull", BASE], check=True, timeout=160)
        iid = art / "image-id"
        subprocess.run(
            [
                "podman",
                "build",
                "--network=none",
                "--pull=never",
                "--iidfile",
                iid,
                "-f",
                ctx / "Containerfile",
                ctx,
            ],
            check=True,
            timeout=160,
        )
        # No GPU, token or network access. Probe files as the exact runtime UID.
        subprocess.run(
            [
                "podman",
                "run",
                "--rm",
                "--pull=never",
                "--network=none",
                "--read-only",
                "--cap-drop=all",
                "--security-opt=no-new-privileges",
                "--user=65532:65532",
                "--memory=256m",
                "--cpus=1",
                "--pids-limit=24",
                "--timeout=20",
                "--env=CUDA=0",
                "--env=PYTHON=1",
                "--entrypoint=/usr/local/bin/python",
                iid.read_text().strip(),
                "-I",
                "-c",
                "from pathlib import Path; import sys,json; r=Path('/opt/arc'); "
                "sys.path.insert(0,str(r)); from tinygrad import Tensor; from tinygrad.nn.onnx import OnnxRunner; "
                "m=OnnxRunner(Tensor((r/'model.onnx').read_bytes(),device='PYTHON')); assert m.graph_outputs==('logits',); "
                "compile((r/'bench.py').read_bytes(),'bench.py','exec'); "
                "assert (r/'model.onnx').open('rb').read(1) and len(json.loads((r/'inputs.json').read_bytes()))==8",
            ],
            check=True,
            timeout=25,
        )
        meta = {
            "image": iid.read_text().strip(),
            "model": WEIGHTS,
            "backend": REV,
            "driver_libraries": drivers,
            "sources": sha(art / "sources.json"),
            "reference": sha(art / "pairs.json"),
        }
        (art / "build.json").write_text(json.dumps(meta, sort_keys=True))


if __name__ == "__main__":
    build(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
