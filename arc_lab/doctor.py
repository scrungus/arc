"""Local discovery only. Never test a remote target or provider credential."""

import ctypes.util
import platform
import shutil
import subprocess


def inspect():
    found = {
        k: shutil.which(k) for k in ("git", "codex", "docker", "podman", "nvidia-smi")
    }

    def bounded(args):
        try:
            p = subprocess.run(args, capture_output=True, text=True, timeout=2)
            return p.stdout.strip()[:240] if p.returncode == 0 else None
        except (OSError, subprocess.TimeoutExpired):
            return None

    return {
        "os": platform.system(),
        "arch": platform.machine(),
        "executables": found,
        "libseccomp": ctypes.util.find_library("seccomp"),
        "codex_version": bounded(["codex", "--version"]),
        "local_gpu": bounded(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"]
        ),
        "network_policy": "no network syscalls during fixture evaluation",
        "remote_hardware": "unprobed",
        "live_agent_allowance": 0,
    }
