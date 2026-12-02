"""Offline planner preflight. Only the static CLI binary is visible inside this root."""

import os
import shutil
import subprocess
from pathlib import Path


def offline_argv(binary, profile, *args):
    binary = Path(binary).resolve(strict=True)
    # Dedicated profile is created by ARC. Refuse links and non-private profiles.
    profile = Path(profile)
    if (
        profile.is_symlink()
        or not profile.is_dir()
        or profile.stat().st_uid != os.getuid()
        or profile.stat().st_mode & 0o077
    ):
        raise ValueError("expected private ARC profile directory owned by this account")
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise ValueError("bubblewrap unavailable")
    return [
        bwrap,
        "--die-with-parent",
        "--new-session",
        "--unshare-all",
        "--clearenv",
        "--dir",
        "/bin",
        "--ro-bind",
        str(binary),
        "/bin/codex",
        "--dir",
        "/profile",
        "--bind",
        str(profile.resolve()),
        "/profile",
        "--tmpfs",
        "/tmp",
        "--dir",
        "/work",
        "--chdir",
        "/work",
        "--dev",
        "/dev",
        "--setenv",
        "HOME",
        "/tmp",
        "--setenv",
        "CODEX_HOME",
        "/profile",
        "--setenv",
        "PATH",
        "/bin",
        "--",
        "/bin/codex",
        *args,
    ]


def probe(lab):
    binary = shutil.which("codex")
    if not binary:
        raise ValueError("Codex CLI unavailable")
    profile = lab.home / "isolated-codex"
    profile.mkdir(mode=0o700, exist_ok=True)

    def run(args):
        proc = subprocess.run(
            offline_argv(binary, profile, *args),
            capture_output=True,
            timeout=6,
            env={},
            check=False,
        )
        if proc.returncode:
            raise ValueError("isolated CLI preflight failed")
        return proc.stdout.decode()

    version = run(["--version"]).strip()
    help_text = run(["exec", "--help"])
    return {
        "version": version,
        "offline_namespace": "passed",
        "advertises_no_tools": "--no-tools" in help_text,
        "device_login_ready": False,
    }
