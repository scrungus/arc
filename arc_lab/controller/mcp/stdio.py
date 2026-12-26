"""Bounded newline JSON-RPC transport for the pinned Codex tools client."""

import json
from . import registry


def respond(message, role, call):
    if not isinstance(message, dict) or "id" not in message:
        return None
    reply = dict(jsonrpc="2.0", id=message["id"])
    method = message.get("method")
    params = message.get("params", {})
    if method == "initialize":
        version = params.get("protocolVersion")
        if version not in ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"):
            version = "2025-11-25"
        result = dict(
            protocolVersion=version,
            capabilities={"tools": {}},
            serverInfo=dict(name="arc", version="1"),
        )
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = dict(tools=registry.advertised(role))
    elif method == "tools/call":
        try:
            name = params["name"]
            args = params.get("arguments", {})
            if name == "tools.invoke" and role in registry.RESEARCH:
                name, args = registry.unpack(role, args)
            else:
                registry.check(role, name, args)
        except (ValueError, TypeError, KeyError, RecursionError):
            value = {"error": "invalid or unavailable tool"}
        else:
            try:
                value = call(dict(name=name, arguments=args))
            except Exception:
                value = {
                    "error": "controller unavailable, retry identical request with same request_id"
                }
        result = dict(
            content=[dict(type="text", text=json.dumps(value))],
            isError="error" in value,
        )
        if not result["isError"]:
            result["structuredContent"] = value
    else:
        return dict(reply, error=dict(code=-32601, message="Method not found"))
    return dict(reply, result=result)


def serve(stdin, stdout, role, call):
    while line := stdin.readline(65537):
        if len(line) > 65536:
            raise ValueError("oversized MCP frame")
        try:
            response = respond(json.loads(line), role, call)
        except (ValueError, TypeError, AttributeError, RecursionError):
            response = dict(
                jsonrpc="2.0",
                id=None,
                error=dict(code=-32700, message="Invalid request"),
            )
        if response is not None:
            stdout.write(json.dumps(response) + "\n")
            stdout.flush()
