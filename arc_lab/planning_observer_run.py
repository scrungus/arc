"""No-provider synthetic observer invocation. Only reviewed controller fixtures are selectable."""
import json
import subprocess
import tempfile
import uuid
from pathlib import Path

IMAGE = "c03725e0f4ab543820ee7a740238fbb865f6599f5702f9664f7d8cd05da677dd"

def run(source):
    # Distinct opaque IDs and partially overlapping buckets. Ambiguity must be preserved.
    fixture = {"mode": "view"}
    for role, buckets in (("issuer", [1, 4]), ("verifier", [4, 7]), ("ballot", [7, 9])):
        fixture[role] = [{"id": role + str(t), "t": t} for t in buckets]
    name = "arc-planning-observer-" + uuid.uuid4().hex
    with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryFile() as output:
        file = Path(folder) / "evaluator.py"
        file.write_bytes(source)
        file.chmod(0o444)
        cmd = ["podman", "run", "--name", name, "--rm", "--pull=never", "--network=none",
               "--read-only", "--user", "65532:65532", "--cap-drop=ALL",
               "--security-opt=no-new-privileges", "--memory=192m", "--cpus=1",
               "--pids-limit=16", "--ulimit", "fsize=65536:65536", "--log-driver=none",
               "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=16m",
               "-v", str(file) + ":/candidate.py:ro", "-i", IMAGE,
               "/usr/bin/python3", "-I", "/candidate.py"]
        try:
            subprocess.run(cmd, input=json.dumps(fixture).encode(), stdout=output,
                           stderr=subprocess.DEVNULL, timeout=12, check=True)
        finally:
            subprocess.run(["podman", "rm", "--ignore", "-f", name], check=True,
                           stdout=subprocess.DEVNULL, timeout=10)
        output.seek(0)
        raw = output.read(4097)
        if len(raw) > 4096:
            raise ValueError("oversized observer response")
        observed = json.loads(raw)
        if observed["shared_id"] is not False or observed["timing"] is not None:
            raise ValueError("unexpected partial-overlap observation")
        return {"fixture": "partial-overlap", "shared_id": False, "timing": None}
