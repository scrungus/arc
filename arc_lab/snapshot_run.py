"""Host-only checkpoint for a single, pre-reserved snapshot inference operation."""
import json
import os
from pathlib import Path
import signal
import subprocess
from uuid import UUID

from . import launcher, snapshot_artifact, source_edits, worker_result
from .bounded_loop import digest, encode
from .codex_inference import planner_events, usage
from .inference import Failure, Result, Usage
from .role_profiles import cli_args


def checkpoint(path, value):
    # Commit without replacing even on duplicate wrapper delivery.
    tmp = path.with_suffix(".partial")
    with tmp.open("xb") as file:
        file.write(encode(value))
        file.flush()
        os.fsync(file.fileno())
    os.link(tmp, path)
    tmp.unlink()
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def record_exit(root, output, code):
    raw = output.read_bytes()
    from .snapshot_diagnostics import summarize
    events = []
    try:
        events = planner_events(raw)
        receipt = usage(events, successful_exit=code == 0)
    except (TypeError, ValueError, KeyError):
        receipt = Usage()
    try:
        early = int((output.parent / "patch-error-count").read_text())
    except (OSError, ValueError):
        early = None
    messages = [e["item"].get("text") for e in events if isinstance(e, dict)
                and e.get("type") == "item.completed" and isinstance(e.get("item"), dict)
                and e["item"].get("type") == "agent_message"]
    final = None
    if messages and isinstance(messages[-1], str):
        try:
            final = worker_result.reason(json.loads(messages[-1]))
        except json.JSONDecodeError:
            pass  # Ordinary patch completion message.
        except source_edits.Rejected:
            final = ""
    checkpoint(root / "exit.json", dict(code=code, receipt=receipt.receipt_id,
               transcript=worker_result.project(raw), worker_reason=final,
               tool_observations=summarize(events, early),
               counters=receipt.counters, output_sha=digest(raw)))


def outcome(root, context, clean):
    try:
        info = json.loads((root / "exit.json").read_bytes())
    except FileNotFoundError:
        raise Failure("unknown_snapshot_exit") from None
    observed = Usage(info["receipt"], info["counters"])
    if not clean or info["code"] or not observed.counters:
        raise Failure("snapshot_cleanup_or_exit", observed)
    if (root / "compile-rejected").exists():
        raise Failure("invalid_output", observed, output_sha=info["output_sha"], subtype="compile_check_failed")
    try:
        data = (root / "artifact").read_bytes()
        if info.get("worker_reason") is not None:
            if not info["worker_reason"] or data != context["source"].encode():
                raise source_edits.Rejected("wrong_fields")
            return Result({"reason": info["worker_reason"]}, observed, info["output_sha"])
        value = snapshot_artifact.candidate(context["path"], context["source"].encode(),
                                            context["base_sha256"], data)
    except (FileNotFoundError, source_edits.Rejected) as exc:
        reason = "artifact_lost" if isinstance(exc, FileNotFoundError) else str(exc)
        raise Failure("invalid_output", observed, output_sha=info["output_sha"], subtype=reason) from None
    return Result(value, observed, digest(data))


def execute(request, record, route):
    operation = request.operation_id
    if str(UUID(operation)) != operation or record is None:
        raise ValueError("expected reserved UUID operation")
    context = request.context
    source_edits.packet(context)  # validate the registered base before staging
    if context["path"] != "src/main.rs" and not (context["path"] == "src/lib.rs" and getattr(record, "tree_seed", None) is not None):
        raise ValueError("unsupported snapshot path")
    root = Path.home() / ".local/state/arc-snapshot-v1" / operation
    root.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    root.mkdir(mode=0o700)  # existing operation is never dispatched again
    (root / "base").write_bytes(context["source"].encode())
    if getattr(record, "tree_seed", None) is not None:
        if getattr(record, "cargo_feedback", False):
            (root / "cargo-feedback-v2").touch(exist_ok=False)
        (root / "tree-path").write_text(context["path"])
        (root / "tree.tar").write_bytes(record.tree_seed)
        (root / "vendor.tar").write_bytes(record.vendor_seed)
    packet = dict(context)
    del packet["source"]
    packet["instructions"] = (f"Use apply_patch to edit snapshot/{context['path']}. "
        "For a patch give a short completion message. If unable to patch, leave the tree unchanged and return only JSON with one nonempty reason string (4096 UTF-8 bytes maximum). " + context["instructions"].split(").", 1)[1])
    # Shell access is disabled. Include the registered source for anchor selection.
    packet["registered_source"] = context["source"]
    args = [launcher.WRAPPER, *route, "--snapshot-v1", operation,
            *cli_args(dict(requested_model=request.model, requested_effort=request.effort))]
    record("launch_intent", None)
    proc = subprocess.Popen(["flock", "--nonblock", "--close", root / "launcher.lock", *args], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        record("wrapper_started", None)
        proc.communicate(encode(packet), timeout=request.timeout_seconds)
    except subprocess.TimeoutExpired:
        pass
    finally:
        # Fence every remaining member of this unique wrapper group before
        # asking Podman to remove its operation-specific containers.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()
        try:
            archive = getattr(record, "archive", None)
            if archive:
                try:
                    info = json.loads((root / "exit.json").read_bytes())
                except FileNotFoundError:
                    try:
                        with (root / "stage/events").open("rb") as stream:
                            partial = worker_result.project(stream.read(1024 * 1024))
                    except FileNotFoundError:
                        pass
                    else:
                        archive(dict(partial, status="partial"))
                else:
                    if "transcript" in info:
                        transcript = dict(info["transcript"], exit_code=info["code"],
                                          observations=info["tool_observations"])
                        errors = info["tool_observations"].get("patch_verification_error_lines")
                        if type(errors) is int and errors > 0:
                            transcript["editor_stderr"] = dict(diagnostic="apply_patch verification failed",
                                                             occurrences=errors, detail="arguments omitted")
                        if (root / "check-log.json").exists():
                            transcript["build_check"] = json.loads((root / "check-log.json").read_bytes())
                        archive(transcript)
        finally:
            clean = cleanup(operation)
    record("wrapper_exited", proc.returncode)
    return outcome(root, context, clean)


def cleanup(operation):
    try:
        result = subprocess.run([launcher.WRAPPER, "snapshot-clean", operation],
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, timeout=45)
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False
