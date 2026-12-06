"""Run staged EXP-09 sources in a Kubernetes evaluation pod."""

import base64
import gzip
import io
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path


def main():
    root = Path("/tmp/exp09")
    root.mkdir()
    worker = root / "worker.py"
    worker.write_bytes(base64.b64decode(os.environ["ARC_EXP09_WORKER"]))
    config_path = root / "config.json"
    output = root / "measurement.json"
    configs = json.loads(os.environ["ARC_EXP09_CONFIGS"])
    for arm in ("BASELINE", "CANDIDATE"):
        encoded = os.environ.pop("ARC_EXP09_" + arm, "")
        if not encoded:
            continue
        source = root / arm
        source.mkdir()
        with tarfile.open(fileobj=io.BytesIO(base64.b64decode(encoded)), mode="r:gz") as archive:
            if any(not (member.isfile() or member.isdir()) for member in archive.getmembers()):
                raise ValueError("nonregular EXP-09 source archive entry")
            archive.extractall(source, filter="data")
        for index, config in enumerate(configs):
            config_path.write_text(json.dumps(config))
            output.unlink(missing_ok=True)
            subprocess.run(
                [sys.executable, "-I", "-B", str(worker), str(source), str(config_path),
                 str(output)],
                check=True,
                env={
                    "PATH": os.environ["PATH"], "HOME": "/tmp", "OMP_NUM_THREADS": "1",
                    "OPENBLAS_NUM_THREADS": "1", "CUBLAS_WORKSPACE_CONFIG": ":4096:8",
                    "LD_LIBRARY_PATH": os.environ.get("LD_LIBRARY_PATH", ""),
                },
                stdout=sys.stderr,
            )
            encoded_result = base64.b64encode(gzip.compress(output.read_bytes())).decode()
            print(f"ARC_EXP09_RESULT {arm} {index} {encoded_result}", flush=True)


if __name__ == "__main__":
    main()
