"""Persist only launch phases and numeric error codes, never command I/O."""
from pathlib import Path
import subprocess

WRAPPER = Path(__file__).resolve().parents[1] / "runner/preflight"


def phase(db, operation, name, code=None):
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS codex_launch_events (
            id INTEGER PRIMARY KEY, operation TEXT NOT NULL, phase TEXT NOT NULL, code INTEGER)""")
        db.execute("INSERT INTO codex_launch_events(operation,phase,code) VALUES(?,?,?)",
                   (operation, name, code))


def probe():
    subprocess.run([WRAPPER, "check-launcher"], stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   check=True, timeout=15)


def preflight(db, operation, probe_backend=None):
    try:
        (probe_backend or probe)()
    except (OSError, subprocess.SubprocessError) as exc:
        phase(db, operation, "failed_before_reservation", getattr(exc, "returncode", None))
        raise
    phase(db, operation, "pinned_launcher_checked" if probe_backend is None else "inference_backend_ready")


def execute(args, data, record, *, timeout=350):
    # Commit intent first. A crash here is deliberately ambiguous.
    if record is None:
        raise ValueError("missing operation launch journal")
    record("launch_intent", None)
    try:
        child = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE)
    except OSError as exc:
        record("wrapper_exec_failed", exc.errno)
        raise
    with child:
        try:
            record("wrapper_started", None)
            stdout, stderr = child.communicate(data, timeout=timeout)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
        record("wrapper_exited", child.returncode)
        return subprocess.CompletedProcess(args, child.returncode, stdout, stderr)


def check_slot(slot):
    subprocess.run([WRAPPER, "slot-ready", slot], check=True, timeout=30,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
