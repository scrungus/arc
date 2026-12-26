"""Read candidate text on stdin. The controller runs this command on a Linux grader."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def grade(source, stage, seed, repeats, image, cpu, stride=3):
    with tempfile.TemporaryDirectory() as root:
        path = Path(root) / "index.py"
        path.write_text(source)
        path.chmod(0o444)
        os.chmod(root, 0o755)
        args = [
            "podman",
            "run",
            "--pull=never",
            "--rm",
            "--network=none",
            "--read-only",
            "--cap-drop=all",
            "--security-opt=no-new-privileges",
            "--pids-limit=8",
            "--user=65532:65532",
            "--memory=256m",
            "--memory-swap=256m",
            "--timeout=100",
            "-v",
            root + ":/input:ro,Z",
            "--entrypoint=python3",
            "-i",
            image,
            "-I",
            "-B",
            "-",
            stage,
            str(seed),
            str(repeats),
            str(cpu),
            str(stride),
        ]
        with (
            Path(__file__).with_name("grader.py").open() as script,
            tempfile.TemporaryFile() as out,
        ):
            subprocess.run(args, stdin=script, stdout=out, timeout=115, check=True)
            if out.tell() > 8192:
                raise ValueError("Oversize result")
            out.seek(0)
            return json.load(out)


if __name__ == "__main__":
    source = sys.stdin.read(65537)
    if len(source) > 65536:
        raise ValueError("Source too large")
    print(json.dumps(grade(source, *sys.argv[1:])))
