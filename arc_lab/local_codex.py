"""Operator-side subscription planner; no token or environment is passed to experiments."""

import json
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import subprocess
import tempfile
import time
from uuid import uuid4

from .token_usage import exec_receipt

from .sessions import command, parse_events, SCHEMA


def bounded(argv, cwd, env, timeout, prompt=b"", include_stderr=False):
    """Hard wall deadline and output ceiling for a CLI process and its local children."""
    with subprocess.Popen(
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if include_stderr else subprocess.DEVNULL,
        cwd=cwd,
        env=env,
        start_new_session=True,
    ) as p:
        try:
            p.stdin.write(prompt)
            p.stdin.close()
            chunks = bytearray()
            end = time.monotonic() + timeout
            with selectors.DefaultSelector() as sel:
                sel.register(p.stdout, selectors.EVENT_READ)
                while True:
                    left = end - time.monotonic()
                    if left <= 0 or not sel.select(left):
                        raise TimeoutError("Codex timeout; no retry")
                    chunk = os.read(p.stdout.fileno(), 8192)
                    if not chunk:
                        break
                    chunks.extend(chunk)
                    if len(chunks) > 65536:
                        raise ValueError("Codex output limit")
            if p.wait(timeout=max(0.001, end - time.monotonic())):
                raise ValueError("Codex unsuccessful exit; no retry")
            return bytes(chunks).decode()
        finally:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def check_cli(binary, cwd, env):
    login = bounded([binary, "login", "status"], cwd, env, 5, include_stderr=True)
    if not re.fullmatch(
        r"\s*Logged in (?:using|with) ChatGPT\s*", login, re.IGNORECASE
    ):
        raise PermissionError("authorized ChatGPT subscription login is required")
    help_text = bounded([binary, "exec", "--help"], cwd, env, 5)
    required = (
        "--ephemeral",
        "--ignore-user-config",
        "--ignore-rules",
        "--output-schema",
        "--json",
        "--sandbox",
        "--skip-git-repo-check",
    )
    if not all(flag in help_text for flag in required):
        raise PermissionError("CLI lacks required session controls")
    # Feature-specific disables are not a complete no-tools guarantee.
    if not re.search(r"^\s*--no-tools(?:\s|$)", help_text, re.M):
        raise PermissionError(
            "CLI does not advertise a blanket --no-tools mode; no session started"
        )


def run_local(lab, c, binary=None):
    m = lab.manifest(c)
    if lab.campaign(c)["state"] != "ready" or not m.get("planner"):
        raise PermissionError(
            "an approved ready campaign with one planner session is required"
        )
    reviewed_digest = lab.verify(c)
    if binary is None:
        raise PermissionError(
            "isolated subscription transport unavailable; run planner-preflight"
        )
    executable = shutil.which(binary)
    if not executable:
        raise ValueError("Codex executable unavailable")
    executable = os.path.abspath(executable)
    env = {
        "HOME": "/nonexistent",
        "PATH": os.pathsep.join(
            [str(Path(executable).parent), "/usr/local/bin", "/usr/bin", "/bin"]
        ),
        "LANG": "C.UTF-8",
    }
    with tempfile.TemporaryDirectory(prefix="arc-planner-") as tmp:
        # The subscription broker uses the account's normal CLI login. No API keys,
        # cloud credentials, alternate endpoints, SSH agent or kubeconfig are inherited.
        check_cli(executable, tmp, env)
        settings = m["planner"]
        with lab.tx():
            row = lab.campaign(c)
            if (
                row["approved"] != reviewed_digest
                or reviewed_digest != lab.verify(c)
                or row["state"] != "ready"
            ):
                raise ValueError("dispatch disabled")
            if lab.db.execute(
                "SELECT 1 FROM events WHERE c=? AND kind='planner_reserved'", (c,)
            ).fetchone():
                raise ValueError("planner session allowance already charged")
            if settings.get("token_limit") == 0:
                raise ValueError("token limit reached")
            operation = str(uuid4())
            lab.event(c, "planner_reserved", {**settings, "operation": operation})
        try:
            schema = Path(tmp) / "answer.schema.json"
            scoped_schema = json.loads(json.dumps(SCHEMA))
            scoped_schema["properties"]["candidate"]["enum"] = list(m["hypotheses"])
            schema.write_text(json.dumps(scoped_schema))
            argv = command(settings["model"], settings["effort"], schema)
            argv[0:2] = [
                executable,
                "-a",
                "never",
                "exec",
                "--ignore-user-config",
                "--ignore-rules",
                "--skip-git-repo-check",
                "--no-tools",
                "-c",
                'forced_login_method="chatgpt"',
                "-c",
                'model_provider="openai"',
            ]
            prompt = json.dumps(
                {
                    "instruction": "Choose a registered diagnostic and explain its predicted effect.",
                    "untrusted_brief_title": m["question"][:250],
                    "choices": m["hypotheses"],
                }
            ).encode()
            start = time.monotonic()
            output = bounded(argv, tmp, env, settings["seconds"], prompt)
            receipt = exec_receipt([json.loads(line) for line in output.splitlines()])
            with lab.tx():
                lab.event(c, "planner_usage", dict(operation=operation,
                          role="mastermind", requested_model=settings["model"], requested_effort=settings["effort"],
                          thread=receipt.get("thread"), reported_usage=receipt.get("usage")))
            result = parse_events(output)
            if result["proposal"]["candidate"] not in m["hypotheses"]:
                raise ValueError(
                    "planner proposed a candidate outside the approved contract"
                )
            with lab.tx():
                # Advisory only. A pause/stop while the planner drains is respected.
                lab.event(
                    c,
                    "planner_proposal",
                    {
                        "proposal": result["proposal"],
                        "reported_usage": result["provider_usage"],
                        "elapsed_seconds": time.monotonic() - start,
                    },
                )
            return result
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            with lab.tx():
                lab.event(c, "planner_blocked", {"reason": type(exc).__name__})
            raise
