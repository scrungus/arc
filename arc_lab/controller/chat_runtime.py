"""One warm, independently admitted chat Job per authenticated workspace."""

import logging
import os
import ssl
import threading
import time
import uuid

from psycopg.types.json import Jsonb
from ..token_usage import counts
from . import chat, chat_context, device, pairing, transfer
from .jobs import SERVICE
from .live_jobs import Runtime
from .storage import connect, digest, encode, retry_conflicts
from . import chat_events

LOG = logging.getLogger(__name__)

# Only these fixed codes cross the subscription boundary. No provider
# messages, CLI stderr, credentials or repository data in diagnostics.
FAILURES = {
    "busy": "The workspace is updating its Codex session. Try again shortly.",
    "login": "Codex sign-in needs attention. Check the workspace connection.",
    "profile": "The workspace could not read its Codex profile.",
    "startup": "The Codex process could not start. Retry, or contact an administrator if this continues.",
    "journal": "The workspace could not open its usage ledger. Contact an administrator.",
    "allowance": "Chat usage has reached its allowance. Review the campaign budget.",
    "request": "The message could not be prepared. Try a shorter message.",
    "launch": "ARC could not launch the chat worker. Try again shortly.",
    "context": "ARC could not prepare the chat context. Retry your message.",
}


def job(image, name=None):
    # Reuse the projected Pod identity. No request contents, bearer tokens or
    # repository material enter the Kubernetes API, logs or termination message.
    body = pairing.login_job(image, "probe")
    name = name or "arc-chat-" + str(uuid.uuid4())
    key = digest(encode(["chat-v1", name, image]))
    body["metadata"].update(
        name=name, labels={"arc.io/chat": "v1"}, annotations={"arc.io/spec": key}
    )
    body["spec"]["activeDeadlineSeconds"] = 3600
    template = body["spec"]["template"]
    template["metadata"]["labels"] = {"app": "arc-subscription", "arc.io/chat": "v1"}
    pod = template["spec"]
    pod["containers"][0]["args"] = ["chat-v1", key]
    pod["volumes"][-1]["projected"]["sources"][0]["secret"]["name"] = (
        "arc-transfer-tls" + os.getenv("ARC_TLS_SUFFIX", "")
    )
    return body


def locked(db, key):
    """Admission order: campaign, thread, message. No exclusive key locks."""
    row = db.execute(
        """SELECT c.* FROM arc_campaign c JOIN arc_chat t ON t.campaign=c.name
        JOIN arc_message m ON m.thread=t.id WHERE m.request=%s FOR NO KEY UPDATE OF c""",
        (key,),
    ).fetchone()
    t = db.execute(
        """SELECT t.* FROM arc_chat t JOIN arc_message m ON m.thread=t.id
        WHERE m.request=%s FOR NO KEY UPDATE OF t""",
        (key,),
    ).fetchone()
    m = db.execute(
        "SELECT * FROM arc_message WHERE request=%s FOR NO KEY UPDATE", (key,)
    ).fetchone()
    return row, t, m


def deliver(db, key, result, reason, partial):
    """Durably hand off the reply before touching the campaign ledger."""
    if isinstance(result, dict) and isinstance(result.get("text"), str):
        result = dict(result, text=result["text"].replace("\x00", ""))
    answer = result.get("text") if isinstance(result, dict) else None
    if not isinstance(answer, str) or not answer:
        answer = partial
    staged = db.execute(
        """UPDATE arc_message SET tool_hash=NULL,transport=NULL,
        answer=coalesce(nullif(%s,''),answer),delivery=%s,
        stop_reason=coalesce(stop_reason,%s),updated=clock_timestamp()
        WHERE request=%s AND state='running' AND delivery IS NULL""",
        (answer.replace("\x00", "")[:65536], Jsonb(dict(result=result)), reason, key),
    )
    if not staged.rowcount and result:
        # Late authenticated journal result. A duplicate after settlement is inert.
        finish(db, key, result, reason=reason)


def finish(db, key, result=None, error=None, reason=None, failure=None):
    """Only restart aborted database units. No external action in this transaction."""
    retry_conflicts(lambda: settle(db, key, result, error, reason, failure))


def settle(db, key, result, error, reason, failure=None):
    with db.transaction():
        campaign, t, m = locked(db, key)
        if not m or (
            m["state"] not in chat.PENDING and not (m["state"] == "unknown" and result)
        ):
            return
        if m["state"] == "running" and m["delivery"] is not None:
            result = m["delivery"]["result"]
            failure = m["delivery"].get("failure")
        reason = m["stop_reason"] or reason
        tokens = receipt = None
        if result is None and not failure and not error:
            if m["state"] != "running":
                failure = "launch"
            elif m["delivery"] is None:
                unresolved(db, key, reason)
                return
            else:
                # Older workers staged a null result without a dispatch marker.
                # Quarantine that envelope like any other unverifiable receipt.
                result = {}
        text = error or FAILURES.get(failure)
        state = "failed"
        if result is not None:
            usage = counts(result.get("usage")) if isinstance(result, dict) else None
            if (
                not usage
                or not all(
                    isinstance(result.get(k), str) and result[k]
                    for k in ("turn", "thread")
                )
                or not 0 < sum(usage) < 10**10
            ):
                # Preserve the original delivery for inspection, but do not let
                # a malformed receipt block every future turn on this workspace.
                db.execute(
                    """UPDATE arc_message SET state='unknown',transport=NULL,tool_hash=NULL,
                    unverified_delivery=delivery,delivery=NULL,
                    stop_reason=coalesce(stop_reason,'interrupted'),updated=now()
                    WHERE request=%s AND state='running'""",
                    (key,),
                )
                return
            tokens = sum(usage)
            receipt = dict(
                usage=result["usage"],
                receipt=digest(encode([result["thread"], result["turn"]])),
            )
            if (
                reason in (None, "interrupted")
                and result.get("state") == "finished"
                and isinstance(result.get("text"), str)
                and 0 < len(result["text"]) <= 65536
            ):
                # A complete journal reply supersedes a transport interruption.
                # Explicit user stops and budget cancellations stay interrupted.
                reason = None
                state, text = "answered", result["text"].replace("\x00", "")
            else:
                text = (
                    m["answer"]
                    or (
                        result.get("text")
                        if isinstance(result.get("text"), str)
                        else None
                    )
                    or "The reply was incomplete. Usage was recorded."
                )
        if state == "answered" and m["kind"] == "question":
            from . import suggestions

            text, card = suggestions.extract(db, campaign, m, text)
            if card:
                db.execute(
                    "UPDATE arc_message SET suggestion=%s WHERE request=%s",
                    (Jsonb(card), key),
                )
        if t["campaign"]:
            db.execute(
                "UPDATE arc_campaign SET chat_reserved=chat_reserved-%s WHERE name=%s",
                (m["reserved"], t["campaign"]),
            )
            if tokens:
                chat.charge(db, t["campaign"], dict(m, tokens=tokens, receipt=receipt))
        db.execute(
            """UPDATE arc_message SET delivery=NULL,transport=NULL,tool_hash=NULL,failure=%s,stop_reason=%s,state=%s,answer=%s,receipt=%s,tokens=%s,reserved=0,updated=now()
                 WHERE request=%s""",
            (failure, reason, state, text, Jsonb(receipt), tokens, key),
        )


def claim(db, only=None):
    with db.transaction():
        if db.execute(
            "SELECT 1 FROM arc_message WHERE state IN ('running','starting')"
        ).fetchone():
            return
        m = db.execute(
            "SELECT * FROM arc_message WHERE state='waiting' ORDER BY ordinal LIMIT 1 FOR UPDATE SKIP LOCKED"
        ).fetchone()
        if not m or only and m["thread"] != only:
            return
        db.execute(
            "UPDATE arc_message SET state='starting',updated=now() WHERE request=%s",
            (m["request"],),
        )
        return m


def unresolved(db, key, reason=None, partial=""):
    # Keep the hold and the last streamed answer. A matching late receipt
    # may settle this operation once, but it must never be resubmitted.
    db.execute(
        """UPDATE arc_message SET state='unknown',tool_hash=NULL,transport=NULL,answer=coalesce(nullif(%s,''),answer),
        stop_reason=coalesce(stop_reason,%s,'interrupted'),updated=now()
        WHERE request=%s AND state='running' AND delivery IS NULL""",
        (partial, reason, key),
    )


def progress(db, key, used, active):
    if type(used) is not int or not 0 <= used < 10**10 or type(active) is not bool:
        raise ValueError("Invalid progress")
    with db.transaction():
        row, thread, m = locked(db, key)
        if not m or m["state"] != "running":
            return "cancelled"
        used = max(used, m["observed_tokens"])
        reason = m["stop_reason"]
        extra = 0
        if not reason and used >= m["reserved"] // 2 and used:
            try:
                free = max(0, chat.available_tokens(db, thread, row, None))
            except ValueError:
                free = 0
            extra = min(free, max(0, used + chat.RESERVE - m["reserved"]))
            if used >= m["reserved"] + extra:
                reason = "budget"
            if extra and row:
                db.execute(
                    "UPDATE arc_campaign SET chat_reserved=chat_reserved+%s WHERE name=%s",
                    (extra, row["name"]),
                )
        db.execute(
            """UPDATE arc_message SET updated=clock_timestamp(),observed_tokens=%s,
            progress_at=CASE WHEN %s THEN clock_timestamp() ELSE progress_at END,
            stop_reason=%s,reserved=reserved+%s WHERE request=%s""",
            (used, active, reason, extra, key),
        )
        return reason


def call(db, channel, m, packet):
    key = str(m["request"])
    with chat_events.stream(key) as events:
        transfer.send(
            channel, encode(dict(packet, request=key, thread=str(m["thread"])))
        )
        return receive_turn(db, channel, m, events)


def receive_turn(db, channel, m, events):
    key = str(m["request"])
    partial = m.get("answer") or ""
    used = m.get("observed_tokens", 0)
    checked = -1
    while True:
        response = device.receive(channel, 1 << 20)
        if response.get("request") != key:
            raise ValueError("Unexpected chat message.")
        if "progress" in response:
            used = response["progress"]
            if type(used) is not int or not 0 <= used < 10**10:
                raise ValueError("Invalid usage")
            # Control reads never queue behind dashboard writes. Serialize
            # only when the worker actually needs a larger spending grant.
            state = db.execute(
                "SELECT stop_reason,reserved FROM arc_message WHERE request=%s AND state='running'",
                (key,),
            ).fetchone()
            reason = state["stop_reason"] if state else "cancelled"
            if (
                not reason
                and used
                and used > checked
                and state["reserved"] - used
                <= min(chat.RESERVE, state["reserved"]) // 2
            ):
                reason = retry_conflicts(
                    lambda: progress(db, key, used, response["active"])
                )
                checked = used
            events.publish(partial, used, response["active"])
            transfer.send(channel, encode(dict(request=key, stop=reason)))
            continue
        if m["state"] == "unknown":
            # A receipt-only request is scoped by the authenticated worker to the
            # original thread and message UUID. It never carries a prompt.
            if response.get("result"):
                finish(db, key, response["result"], reason=response.get("reason"))
            elif not response.get("unresolved"):
                raise ValueError("Invalid journal response.")
            return False
        if response.get("unresolved"):
            retry_conflicts(
                lambda: unresolved(db, key, response.get("reason"), partial)
            )
            return False
        if "failure" in response:
            failure = response["failure"]
            if (
                not isinstance(failure, str)
                or failure not in FAILURES
                or used
                or partial
                or set(response) != {"request", "failure"}
            ):
                unresolved(db, key, partial=partial)
                return False
            LOG.warning("Chat before dispatch (%s)", failure)
            db.execute(
                """UPDATE arc_message SET tool_hash=NULL,transport=NULL,
                delivery=%s,updated=clock_timestamp()
                WHERE request=%s AND state='running' AND delivery IS NULL""",
                (Jsonb(dict(result=None, failure=failure)), key),
            )
            finish(db, key)
            return False
        if "result" in response:
            result = response["result"]
            if result is None:
                unresolved(db, key, partial=partial)
                return False
            retry_conflicts(
                lambda: deliver(db, key, result, response.get("reason"), partial)
            )
            finish(db, key)
            return bool(
                not response.get("reason")
                and isinstance(result, dict)
                and result.get("state") == "finished"
            )
        if "snapshot" in response:
            partial = response["snapshot"]
        else:
            partial += response["delta"]
        partial = partial.replace("\x00", "")[:65536]
        events.publish(partial, used, True)


class Service:
    def __init__(self, image, driver):
        self.image = image
        self.driver = driver
        self.cancel = pairing.Cancellation()
        self.wake = threading.Event()

    def wait(self, seconds):
        self.wake.wait(seconds)
        self.wake.clear()

    def work(self, db, m):
        t = db.execute("SELECT * FROM arc_chat WHERE id=%s", (m["thread"],)).fetchone()
        if t["audience"] != chat.audience():
            raise ValueError("Wrong workspace.")
        first = m
        binding = m.get("transport")
        existing = None
        if binding:
            name = binding["name"]
            device.check(name == "arc-chat-" + str(uuid.UUID(name[9:])))
            current = self.driver.runtime.request("/" + name)
            if current and not pairing.terminal(current):
                body = job(binding["image"], name)
                existing = (binding["uid"], binding["pod"])
        if not existing:
            body = job(self.image)

        def run(channel, identity):
            device.check(device.receive(channel) == ["chat-v1", *identity])
            channel.settimeout(115)
            deadline = time.monotonic() + 135
            m = first
            for index in range(15):
                from contextlib import ExitStack

                with ExitStack() as stack:
                    t.update(_stack=stack, _warm=index > 0)
                    if m["state"] in ("running", "unknown"):
                        if existing:
                            # Restore only the exact original read grant. Never
                            # transmit a prompt or start a replacement inference.
                            if m["tool_hash"] and not m["stop_reason"]:
                                revision = binding.get("revision", t["revision"])
                                pin, _ = chat_context.inspect(dict(t, revision=revision), "")
                                device.check(pin == revision)
                            db.execute(
                                """UPDATE arc_message SET updated=clock_timestamp()
                                WHERE request=%s AND state='running'""",
                                (m["request"],),
                            )
                            call(db, channel, m, dict(resume=True))
                        else:
                            call(db, channel, m, dict(recover=True))
                        break
                    try:
                        prompt, sources = chat_context.build(db, t, m)
                    except chat_context.ContextError as exc:
                        finish(db, m["request"], error=str(exc), failure="context")
                        break
                    except ValueError:
                        finish(
                            db,
                            m["request"],
                            failure="context",
                        )
                        break
                    allowance = chat.spent(db, t["id"]) + m["reserved"]
                    packet = dict(message=prompt, allowance=allowance)
                    tool_hash = None
                    if os.getenv("ARC_MCP_HOST"):
                        from .mcp import api

                        api.configure(packet)
                        row = db.execute(
                            "SELECT * FROM arc_campaign WHERE name=%s", (t["campaign"],)
                        ).fetchone()
                        packet["mcp"]["profile"] = (
                            api.chat_profile(row)[0] if row else "chat_draft"
                        )
                        tool_hash = digest(packet["mcp"]["token"].encode())
                    transport = dict(
                        revision=t["_turn_revision"],
                        name=body["metadata"]["name"],
                        image=self.image,
                        uid=identity[2],
                        pod=identity[3],
                    )
                    if not db.execute(
                        """UPDATE arc_message SET state='running',sources=%s,tool_hash=%s,transport=%s,updated=now(),progress_at=now()
                            WHERE request=%s AND state='starting' RETURNING request""",
                        (Jsonb(sources), tool_hash, Jsonb(transport), m["request"]),
                    ).fetchone():
                        break
                    if not call(db, channel, m, packet):
                        return
                if index == 14:
                    break
                until = min(deadline, time.monotonic() + 30)
                m = None
                while not self.cancel.is_set() and time.monotonic() < until:
                    # Creation transfers the transcript, but a campaign needs a
                    # new process with its own authenticated read capabilities.
                    if (
                        not t["campaign"]
                        and db.execute(
                            "SELECT campaign FROM arc_chat WHERE id=%s", (t["id"],)
                        ).fetchone()["campaign"]
                    ):
                        break
                    m = claim(db, t["id"])
                    if (
                        m
                        or db.execute(
                            "SELECT 1 FROM arc_message WHERE state='waiting'"
                        ).fetchone()
                    ):
                        break
                    self.wait(1)
                if not m:
                    break
            transfer.send(channel, encode(dict(close=True)))

        args = {"existing": existing} if existing else {}
        self.driver.transport(body, "arc-transfer", self.cancel, run, **args)

    def check_receipt(self, db):
        # Only check while idle. A missing journal entry does not spin up
        # another Job on every poll. A later operator check is read-only too.
        m = db.execute("""SELECT * FROM arc_message WHERE state='unknown'
            AND receipt_checked_at IS NULL ORDER BY ordinal LIMIT 1""").fetchone()
        if not m:
            return False
        try:
            self.work(db, m)
        finally:
            db.execute(
                """UPDATE arc_message SET receipt_checked_at=now()
                WHERE request=%s AND state='unknown'""",
                (m["request"],),
            )
        return True

    def loop(self):
        while not self.cancel.is_set():
            try:
                with connect() as db:
                    if not db.execute(
                        "SELECT pg_try_advisory_lock(12401659) ok"
                    ).fetchone()["ok"]:
                        self.wait(2)
                        continue
                    while not self.cancel.is_set():
                        # Recover delivery first, then reattach or read the journal.
                        old = db.execute(
                            """SELECT * FROM arc_message WHERE state IN ('starting','running') LIMIT 1"""
                        ).fetchone()
                        if old and old["delivery"] is not None:
                            finish(db, old["request"])
                            continue
                        if old and old["state"] == "starting":
                            # The paid request cannot be sent before the running
                            # transition and its Job identity commit together.
                            db.execute(
                                """UPDATE arc_message SET state='waiting'
                                WHERE request=%s AND state='starting'""",
                                (old["request"],),
                            )
                            continue
                        message = old or claim(db)
                        if not message:
                            if self.check_receipt(db):
                                continue
                            self.wait(2)
                            continue
                        try:
                            self.work(db, message)
                        except Exception as exc:
                            LOG.warning(
                                "Chat delivery interrupted (%s)", type(exc).__name__
                            )
                            if self.cancel.is_set():
                                return
                            if old and old["transport"]:
                                current = self.driver.runtime.request(
                                    "/" + old["transport"]["name"]
                                )
                                if not current or pairing.terminal(current):
                                    db.execute(
                                        """UPDATE arc_message SET transport=NULL
                                        WHERE request=%s AND delivery IS NULL""",
                                        (old["request"],),
                                    )
                            elif old:
                                unresolved(db, old["request"])
                            else:
                                # A failed launch may be reported only before
                                # dispatch. Never release a running turn's hold.
                                with db.transaction():
                                    _, _, current = locked(db, message["request"])
                                    if current and current["state"] == "starting":
                                        finish(db, current["request"])
                            self.wait(1)
            except Exception as exc:
                LOG.warning("Chat worker unavailable (%s)", type(exc).__name__)
                self.wait(3)

    def close(self):
        self.cancel.set()
        self.wake.set()


def start(image):
    if not image:
        raise ValueError("subscription image required")
    chat.audience()
    tls = ssl.create_default_context(cafile=str(SERVICE / "ca.crt"))
    runtime = Runtime(tls, os.environ["ARC_INFERENCE_NAMESPACE"])
    service = Service(image, pairing.Driver(runtime))
    threading.Thread(target=service.loop, daemon=True).start()
    return service
