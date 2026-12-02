"""Offline Codex planning protocol. No campaign has permission to launch a live CLI."""

import json
import re
import subprocess

from .core import METHODS

SCHEMA = {
    "type": "object",
    "properties": {
        "candidate": {"type": "string", "enum": list(METHODS)},
        "rationale": {"type": "string", "maxLength": 512},
    },
    "required": ["candidate", "rationale"],
    "additionalProperties": False,
}


def command(model, effort, schema):
    if not re.fullmatch(r"[a-zA-Z0-9._-]{1,64}", model) or effort not in (
        "low",
        "medium",
        "high",
    ):
        raise ValueError("invalid session settings")
    return [
        "codex",
        "exec",
        "--ephemeral",
        "--json",
        "--sandbox",
        "read-only",
        "--model",
        model,
        "-c",
        f'model_reasoning_effort="{effort}"',
        "--output-schema",
        str(schema),
        "-",
    ]


def parse_events(lines):
    if len(lines) > 65536:
        raise ValueError("session output too large")
    answer = None
    usage = None
    finished = False
    for line in lines.splitlines():
        e = json.loads(line)
        kind = e.get("type")
        if kind in ("error", "turn.failed"):
            raise ValueError("session failure: manual review")
        if (
            kind == "item.completed"
            and e.get("item", {}).get("type") == "agent_message"
        ):
            answer = json.loads(e["item"]["text"])
        if kind == "turn.completed":
            finished = True
            usage = e.get("usage")
    if (
        not finished
        or not isinstance(answer, dict)
        or set(answer) != {"candidate", "rationale"}
    ):
        raise ValueError("incomplete or invalid session")
    if (
        answer["candidate"] not in METHODS
        or not isinstance(answer["rationale"], str)
        or not 0 < len(answer["rationale"]) <= 512
    ):
        raise ValueError("invalid proposal")
    if usage is not None:
        if not isinstance(usage, dict):
            raise ValueError("invalid usage record")
        usage = {
            k: v
            for k, v in usage.items()
            if k in ("input_tokens", "cached_input_tokens", "output_tokens")
            and type(v) == int
            and v >= 0
        }
    return {"proposal": answer, "provider_usage": usage}


def plan_session(handoff, model, effort, schema, timeout, *, transport=None):
    if transport is None:
        raise PermissionError(
            "live Codex sessions require a separate approved broker identity"
        )
    if not 1 <= timeout <= 60:
        raise ValueError("invalid timeout")
    try:
        p = transport(
            command(model, effort, schema), input=json.dumps(handoff), timeout=timeout
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("session timed out; no retry") from exc
    if p.returncode:
        raise ValueError("session exited unsuccessfully; no retry")
    return parse_events(p.stdout)
