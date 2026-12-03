"""Aggregate observations from pinned CLI events without retaining tool inputs."""
import re
import sys
from collections import Counter
from pathlib import PurePosixPath

TARGET = PurePosixPath("/work/snapshot/src/main.rs")


def relation(path):
    if not isinstance(path, str) or not path or ".." in PurePosixPath(path).parts:
        return "unknown"
    name = PurePosixPath("/work") / path
    if name == TARGET:
        return "target"
    if name.is_relative_to("/work/snapshot"):
        return "other_snapshot_path"
    return "outside_snapshot"


def summarize(events, early_errors):
    counts = Counter()
    for event in events:
        if not isinstance(event, dict):
            continue
        item = event.get("item")
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if event.get("type") == "item.started" and kind == "file_change":
            counts["file_change_started"] += 1
        if event.get("type") != "item.completed":
            continue
        if kind == "file_change":
            status = item.get("status")
            if status not in ("completed", "failed"):
                status = "unknown"
            counts["file_change_" + status] += 1
            changes = item.get("changes")
            for change in changes if isinstance(changes, list) else ():
                if isinstance(change, dict):
                    counts[status + "_" + relation(change.get("path"))] += 1
        elif kind in ("command_execution", "mcp_tool_call", "collab_tool_call"):
            counts["other_tool_completions"] += 1
    return dict(version=1, counts=dict(counts), patch_verification_error_lines=early_errors)


def filter_errors(stream):
    # Match the CLI logger prefix only at the start of a line. Drain the
    # entire stream, including large lines, without retaining their payloads.
    pattern = rb"^\S{1,40} +ERROR codex_core::tools::router: error=apply_patch verification failed:"
    count = 0
    start = True
    while chunk := stream.readline(4096):
        if start and re.match(pattern, chunk):
            count += 1
        start = chunk.endswith(b"\n")
    return count


if __name__ == "__main__":
    print(filter_errors(sys.stdin.buffer))
