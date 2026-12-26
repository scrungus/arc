"""Private Codex App Server client for subscription turns with external auth."""

import contextlib
import hashlib
import json
import os
import select
import subprocess
import tempfile
import time
from collections import deque

from ..token_usage import counts
from . import session


class RenewalRequired(RuntimeError):
    """Only the existing profile owner may renew credentials."""


def _grant():
    # Inside the trusted profile mount only. A private app-server gets no
    # refresh credential and cannot overwrite the managed login.
    try:
        profile = json.loads((session.PROFILE / "auth.json").read_bytes())
        tokens = profile["tokens"]
        account, access = tokens["account_id"], tokens["access_token"]
        if profile.get("auth_mode", "chatgpt") == "chatgpt" and all(
            type(v) is str and 0 < len(v) <= 32768 for v in (account, access)
        ):
            return dict(chatgptAccountId=account, accessToken=access)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    raise RenewalRequired("managed login unavailable")


def _digest(value):
    return hashlib.sha256(session.encode(value)).hexdigest()


def _charge(previous, total):
    keys = ("inputTokens", "outputTokens", "cachedInputTokens", "reasoningOutputTokens")
    if not all(type(total[k]) is int and 0 <= total[k] < 2**63 for k in keys):
        raise ValueError("invalid Codex totals")
    delta = [total[k] - previous.get(k, 0) for k in keys]
    usage = dict(
        zip(
            (
                "input_tokens",
                "output_tokens",
                "cached_input_tokens",
                "reasoning_output_tokens",
            ),
            delta,
        )
    )
    if not counts(usage):
        raise ValueError("missing or inconsistent Codex usage")
    return usage


class Server:
    """One isolated process. Only the profile owner can rotate credentials."""

    def __init__(self):
        self.delta = None
        self.managed = False
        self.observe = None
        self.status = "unknown"
        self.started = False
        self.errors = 0
        self.reconnects = 0
        self.model = None
        self.activity = deque(maxlen=64)
        self.refreshed = False
        self.access_hash = None
        self.thread = None
        self.history = None
        self.previous = {}
        self.steps = []
        self.seq = 0
        self.buffer = b""
        self.process = None

    def __enter__(self):
        self.resources = contextlib.ExitStack()
        return self

    def __exit__(self, *exc):
        self.resources.close()
        self.access_hash = None

    def start(self, args, *, cwd=None, values=None, persistent=None, **options):
        # Keep client databases and logs outside the agent sandbox.
        home = self.resources.enter_context(
            tempfile.TemporaryDirectory(dir=session.PROFILE.parent / "turns")
        )
        args = args + ["-c", 'cli_auth_credentials_store="ephemeral"', "app-server"]
        env = dict(session.ENV, CODEX_HOME=home, **(values or {}))
        if cwd is None:
            env.update(HOME=home, TMPDIR=home)
        self.managed = True
        self.connect(args, cwd=cwd or home, env=env)
        self._login()
        if persistent:
            from .continuity import History

            self.history = History(persistent, self.account, home, args)
            parent = self.history.restore()
            if parent:
                self.resume(*parent, **options)
                if self.model != self.history.parent["model"]:
                    raise ValueError("changed model")
            else:
                self.start_thread(ephemeral=False, **options)
        else:
            self.start_thread(**options)
        if cwd is not None and self.cwd != str(cwd):
            raise ValueError("unexpected research working directory")

    def connect(self, args, *, cwd=None, env=None, stderr=subprocess.DEVNULL):
        """Open a private stdio connection, including through a container launcher."""
        self.process = self.resources.enter_context(
            subprocess.Popen(
                args,
                cwd=cwd,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=stderr,
                start_new_session=True,
            )
        )
        self.resources.callback(session.stop_group, self.process.pid)
        os.set_blocking(self.process.stdin.fileno(), False)
        self._rpc(
            "initialize",
            clientInfo=dict(name="arc", version="1"),
            capabilities=dict(experimentalApi=True),
        )
        self._send(dict(method="initialized"))

    def start_thread(self, *, ephemeral=True, **options):
        result = self._rpc(
            "thread/start",
            ephemeral=ephemeral,
            approvalPolicy="never",
            **options,
        )
        self.model = result.get("model")
        self.cwd = result["thread"].get("cwd")
        self.thread = result["thread"]["id"]
        if not self.thread:
            raise ValueError("missing Codex thread")

    def resume(self, checkpoint, path, **options):
        _charge({}, checkpoint["total"])
        result = self._rpc(
            "thread/resume",
            threadId=checkpoint["thread"],
            path=str(path),
            approvalPolicy="never",
            **options,
        )
        thread = result["thread"]
        if (
            thread["id"] != checkpoint["thread"]
            or not thread.get("turns")
            or thread["turns"][-1]["id"] != checkpoint["turn"]
            or thread["turns"][-1]["status"] != "completed"
        ):
            raise ValueError("unverified history")
        self.model, self.cwd, self.thread = result["model"], thread["cwd"], thread["id"]
        self.previous = checkpoint["total"]

    def _login(self):
        grant = _grant()
        if self.thread and self.account != grant["chatgptAccountId"]:
            raise RenewalRequired("account changed")
        if self.thread and self.access_hash == _digest(grant):
            return
        result = self._rpc("account/login/start", type="chatgptAuthTokens", **grant)
        if result.get("type") != "chatgptAuthTokens":
            raise RenewalRequired("Codex authentication failed")
        self.account = grant["chatgptAccountId"]
        self.access_hash = _digest(grant)

    def _send(self, value):
        data = memoryview(session.encode(value) + b"\n")
        pipe = self.process.stdin.fileno()
        while data:
            wait = self.deadline - time.monotonic()
            if wait <= 0 or not select.select([], [pipe], [], wait)[1]:
                raise TimeoutError("Codex request timed out")
            data = data[os.write(pipe, data) :]

    monitor = None

    def _receive(self):
        while True:
            while b"\n" not in self.buffer:
                wait = self.deadline - time.monotonic()
                if wait <= 0:
                    raise TimeoutError("Codex response timed out")
                if not select.select(
                    [self.process.stdout],
                    [],
                    [],
                    min(1, wait) if self.monitor else wait,
                )[0]:
                    if self.monitor:
                        self.monitor()
                        continue
                    raise TimeoutError("Codex response timed out")
                chunk = os.read(self.process.stdout.fileno(), 65536)
                if not chunk or len(self.buffer) + len(chunk) > 2**21:
                    raise ValueError("invalid Codex frame")
                self.buffer += chunk
            line, self.buffer = self.buffer.split(b"\n", 1)
            event = json.loads(line)
            if "id" not in event or "method" not in event:
                return event
            if (
                not self.managed
                or event["method"] != "account/chatgptAuthTokens/refresh"
            ):
                raise ValueError("unsupported Codex request")
            grant = _grant()
            if (
                self.refreshed
                or grant["chatgptAccountId"] != self.account
                or event["params"].get("previousAccountId") != self.account
                or _digest(grant) == self.access_hash
            ):
                raise RenewalRequired("await managed renewal")
            self.refreshed = True
            self.access_hash = _digest(grant)
            self._send(dict(id=event["id"], result=grant))

    def _rpc(self, method, **params):
        self.seq += 1
        self._send(dict(id=self.seq, method=method, params=params))
        for _ in range(256):
            event = self._receive()
            if "id" in event:
                if event["id"] == self.seq and "error" in event:
                    self.status = session.provider_status(str(event["error"]).lower())
                if event["id"] != self.seq or "error" in event:
                    raise RuntimeError("Codex request failed")
                return event["result"]
        raise ValueError("too many Codex notifications")

    def _reply(self, message, *, schema=None):
        started = self._rpc(
            "turn/start",
            threadId=self.thread,
            input=[dict(type="text", text=message)],
            **({"outputSchema": schema} if schema is not None else {}),
        )
        turn = started["turn"]["id"]
        self.started = True
        total = None
        actions = set()
        observed = set()
        self.steps = []
        text = ""
        if self.monitor:
            self.monitor(turn, "turn/started")
        while True:
            if time.monotonic() >= self.deadline:
                raise TimeoutError("Codex response timed out")
            event = self._receive()
            if self.monitor:
                self.monitor()
            params = event.get("params", {})
            if params.get("threadId") != self.thread:
                continue
            method = event.get("method")
            if method == "turn/completed" and params["turn"]["id"] == turn:
                if params["turn"].get("error"):
                    self.status = session.provider_status(
                        str(params["turn"]["error"]).lower()
                    )
                if total is None:
                    raise ValueError("missing Codex receipt")
                usage = _charge(self.previous, total)
                self.previous = total
                ok = params["turn"]["status"] == "completed" and 0 < len(text) <= 65536
                return dict(
                    state="finished" if ok else "failed",
                    usage=usage,
                    text=text if ok else "",
                    turn=turn,
                    thread=self.thread,
                )
            if params.get("turnId") != turn:
                continue
            if method == "error":
                self.errors += 1
                self.reconnects += int(params.get("willRetry") is True)
                self.status = session.provider_status(
                    str(params.get("error", "")).lower()
                )
            if self.observe and method in ("item/started", "item/completed"):
                self.observe(method, params["item"])
            if self.monitor:
                self.monitor(turn, method, params)
            if method == "item/agentMessage/delta" and self.delta:
                self.delta(params["delta"])
            if method == "thread/tokenUsage/updated":
                current = params["tokenUsage"]["total"]
                prior = total or self.previous
                if current != prior and (
                    prior or current["inputTokens"] or current["outputTokens"]
                ):
                    delta = _charge(prior, current)
                    self.steps.append(dict(usage=delta, actions=sorted(actions)))
                    actions.clear()
                    total = current
            if method in ("item/started", "item/completed"):
                item = params["item"]
                key = item.get("id")
                if key and key in observed:
                    if method == "item/started":
                        continue
                elif item["type"] == "mcpToolCall":
                    from .mcp.registry import TOOLS

                    tool = item.get("tool")
                    if tool == "tools.invoke" and isinstance(
                        item.get("arguments"), dict
                    ):
                        tool = (item.get("arguments") or {}).get("name")
                    actions.add(
                        tool if isinstance(tool, str) and tool in TOOLS else "other"
                    )
                elif item["type"] in (
                    "commandExecution",
                    "fileChange",
                    "webSearch",
                    "contextCompaction",
                ):
                    actions.add(item["type"])
                if key:
                    observed.add(key)
            if method == "item/completed":
                item = params["item"]
                if item["type"] == "agentMessage":
                    text = item["text"]
                elif item["type"] in ("commandExecution", "fileChange"):
                    status = item.get("exitCode")
                    self.activity.append(
                        dict(
                            type="item.completed",
                            item=dict(
                                type=(
                                    "command_execution"
                                    if item["type"] == "commandExecution"
                                    else "file_change"
                                ),
                                status=session.excerpt(item.get("status", ""), 40),
                                exit_code=(
                                    status
                                    if type(status) is int and -256 <= status <= 255
                                    else None
                                ),
                                output=session.excerpt(
                                    item.get("aggregatedOutput", ""), 512
                                ),
                            ),
                        )
                    )


def research(spec, values=None, hosts=None):
    """Use the approved research profile with no access to a refresh token."""
    from .mcp.registry import launcher

    role = spec["mcp"].get("profile", spec["role"])
    args = (
        session.BASE
        + session.environment_args(values, hosts)
        + session.tool_args(spec)
        + launcher(role)
        + [
            "-c",
            "model_reasoning_effort=" + json.dumps(spec["effort"]),
        ]
    )
    options = (
        {} if spec["model"] == "subscription-default" else {"model": spec["model"]}
    )
    server = Server()
    try:
        with server:
            server.deadline = time.monotonic() + spec["timeout"]
            server.start(
                args,
                cwd=session.WORK,
                **(
                    {"persistent": spec}
                    if spec["packet"].get("history") and not values
                    else {}
                ),
                **({"values": values} if values else {}),
                **options,
            )
            from .turn_output import schema

            response_role = spec["packet"].get("response_role")
            if response_role and response_role != role:
                raise ValueError("Mismatched final response role")
            history = getattr(server, "history", None)
            if history:
                history.journal(server)
            reply = server._reply(
                session.prompt(
                    spec, values, hosts, parent=history.parent if history else None
                ).decode(),
                schema=schema(role) if response_role else None,
            )
            ticket = None
            if history:
                # Optional history persistence must never swallow a terminal charge.
                with contextlib.suppress(
                    OSError, ValueError, TypeError, KeyError, IndexError
                ):
                    ticket = history.checkpoint(server, reply)
    except RenewalRequired:
        server.status = "expired_session"
    except TimeoutError:
        server.status = "provider_unavailable"
    except (
        OSError,
        RuntimeError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        RecursionError,
    ):
        pass
    else:
        events, code = terminal_events(reply, server.activity)
        events[0].update(
            model=server.model,
            errors=server.errors,
            reconnects=server.reconnects,
            turn_id=reply["turn"],
            steps=server.steps,
            checkpoint=ticket,
            resumed=bool(history and history.parent),
        )
        return events, code
    # Keep bounded evidence after interruption without claiming a usage receipt.
    events = [dict(type="turn.started")] if server.started else []
    return [
        *events,
        *server.activity,
        dict(type="error", provider_status=server.status),
    ], -1


def terminal_events(reply, activity):
    # Feed the ordinary workspace collector and receipt verifier exactly one
    # terminal event. Never synthesize usage from a partial stream.
    events = [
        dict(type="thread.started", thread_id=reply["thread"]),
        dict(type="turn.started"),
        *activity,
        dict(
            type="item.completed", item=dict(type="agent_message", text=reply["text"])
        ),
        dict(type="turn.completed", usage=reply["usage"]),
    ]
    return events, 0 if reply["state"] == "finished" else 1
