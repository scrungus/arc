"""Only the registered, trusted fixture evaluator is executable."""

import json
import re
import subprocess
import sys
import time
import uuid


def validate_image(image):
    # Require a content digest, also ruling out option injection and tags.
    if not re.fullmatch(r"[a-z0-9][a-z0-9./_-]*@sha256:[0-9a-f]{64}", image):
        raise ValueError("supply a locally available image by repository@sha256:digest")


def evaluate(script, plan, timeout, image=None):
    start = time.monotonic()
    if image is None:
        cmd = [sys.executable, "-I", "-B", str(script)]
        p = subprocess.run(
            cmd,
            input=json.dumps(plan),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=True,
            cwd=script.parent,
            env={},
        )
    else:
        validate_image(image)
        name = "arc-trial-" + uuid.uuid4().hex
        # Trusted controller invokes the daemon. No mounts or environment pass through.
        cmd = [
            "docker",
            "run",
            "--pull=never",
            "--rm",
            "--name",
            name,
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--user=65534:65534",
            "--pids-limit=16",
            "--memory=192m",
            "--cpus=1",
            "--entrypoint=python3",
            "-i",
            image,
            "-I",
            "-B",
            "-c",
            script.read_text(),
        ]
        try:
            p = subprocess.run(
                cmd,
                input=json.dumps(plan),
                capture_output=True,
                text=True,
                timeout=timeout,
                check=True,
            )
        except subprocess.TimeoutExpired:
            # Only the unique container allocated by this controller invocation.
            subprocess.run(
                ["docker", "rm", "-f", name], capture_output=True, timeout=5, check=True
            )
            raise
    return json.loads(p.stdout), time.monotonic() - start
