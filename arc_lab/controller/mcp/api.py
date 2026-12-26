"""Private turn API. Separate TLS listener, no dashboard routes or browser auth."""

import json
import logging
import os
import re
import secrets
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from ..storage import connect, digest, encode
from ..workspace import require
from . import artifacts, operations, registry

CERTS = Path("/mcp-tls")
LOG = logging.getLogger(__name__)


def configure(request):
    token = secrets.token_hex(32)
    request["mcp"] = dict(
        token=token, host=os.environ["ARC_MCP_HOST"], ca=(CERTS / "ca.crt").read_text()
    )


def issue(db, identity, request):
    token = request["mcp"]["token"]
    db.execute(
        """INSERT INTO arc_mcp_turn(attempt,token_hash,expires)
        VALUES (%s,%s,to_timestamp(%s))""",
        (identity["attempt"], digest(token.encode()), identity["expires"]),
    )


def chat_profile(row):
    from .. import execution

    return "chat_knowledge", execution.generate(row)


def chat_grant(db, token):
    return db.execute(
        """SELECT t.campaign,coalesce(m.transport->>'revision',t.revision) AS revision,
                  m.request FROM arc_message m
        JOIN arc_chat t ON m.thread=t.id
        WHERE m.state='running' AND m.tool_hash=%s AND m.delivery IS NULL
        AND m.updated>clock_timestamp()-interval '90 seconds'
        AND m.stop_reason IS NULL AND m.observed_tokens<m.reserved""",
        (digest(token.encode()),),
    ).fetchone()


def chat_call(db, token, body, active):
    # No write, transaction or row lock across a Git/network read. Recheck
    # the grant after the read, including cancellation and budget exhaustion.
    from .. import chat_events

    source = None
    try:
        require(set(body) == {"name", "arguments"} and len(encode(body)) <= 65536)
        row = db.execute(
            "SELECT * FROM arc_campaign WHERE name=%s", (active["campaign"],)
        ).fetchone()
        profile, policy = chat_profile(row) if row else ("chat_draft", {})
        require(not registry.check(profile, body["name"], body["arguments"]))
        if body["name"] == "tools.search":
            from .. import environments

            result = environments.discover(
                db, active["campaign"], profile, body["arguments"]
            )
        elif body["name"] in registry.REPO_READS:
            from ..repository_tools import chat_read

            result = chat_read(
                active["request"], active["revision"], body["name"], body["arguments"]
            )
            if "text" in result:
                source = dict(
                    path=result["path"], line=result["line"], commit=result["revision"]
                )
        else:
            turn = dict(
                role="mastermind",
                campaign=active["campaign"],
                spec=dict(live=policy, snapshot=dict(base=active["revision"])),
            )
            with db.transaction():
                db.execute("SET LOCAL statement_timeout='4s'")
                result = operations.invoke(db, turn, body["name"], body["arguments"])
        require(len(encode(result)) <= 32768)
        if chat_grant(db, token) != active:
            return {"error": "turn inactive"}
        chat_events.record(active["request"], source)
        return result
    except (KeyError, ValueError, TypeError, OverflowError, AttributeError):
        return {"error": "invalid request or inaccessible record"}


def research_turn(db, token, *, lock):
    return db.execute(
        """SELECT s.attempt,s.operation,s.role,w.campaign,c.github_project,c.external_hosts,w.spec,w.cancel_reason,t.investigation,m.calls,m.bytes
        FROM arc_mcp_turn m JOIN arc_workspace s USING(attempt)
        JOIN arc_work w ON w.operation=s.operation JOIN arc_campaign c ON c.name=w.campaign
        JOIN arc_turn t ON t.operation=s.operation AND t.role=s.role
        WHERE m.token_hash=%s AND m.expires>clock_timestamp()
        AND s.state='consuming' AND s.job_uid::text=t.job_uid AND t.state='submitted'
        AND w.state='submitted' AND w.spec->>'coordination'='mcp-v1' AND c.desired='running' AND c.approved::text=w.spec->>'revision'
        AND c.blockers='[]' AND c.unknowns=c.waived_unknowns
        """
        + (" FOR NO KEY UPDATE OF w,t,s,m" if lock else ""),
        (digest(token.encode()),),
    ).fetchone()


def repository_result(db, token, body):
    # The worker can be paused or revoked during Git I/O. Only the locked
    # recheck below can charge and release this result to the caller.
    from .. import agent_env
    from ..secret_filter import contains

    turn = research_turn(db, token, lock=False)
    if not turn or turn["cancel_reason"]:
        return None, {"error": "turn inactive"}
    if turn["calls"] >= 128 or turn["bytes"] >= 1024 * 1024:
        return None, {"error": "turn tool budget exhausted"}
    if agent_env.enabled() and contains(body, agent_env.resolve(db, turn["campaign"])):
        return None, {"error": "Remove secret values from tool data."}
    try:
        return turn, operations.invoke(db, turn, body["name"], body["arguments"])
    except (KeyError, ValueError, TypeError, OverflowError, AttributeError):
        return turn, {"error": "invalid request or inaccessible record"}


def call(db, token, body):
    require(re.fullmatch("[0-9a-f]{64}", token))
    active = chat_grant(db, token)
    if active:
        return chat_call(db, token, body, active)
    original = None
    if (
        isinstance(body, dict)
        and isinstance(body.get("name"), str)
        and body["name"] in registry.REPO_READS
    ):
        require(set(body) == {"name", "arguments"} and len(encode(body)) <= 65536)
        original, page = repository_result(db, token, body)
        if not original:
            return page
    with db.transaction():
        db.execute("SET LOCAL statement_timeout='4s'")
        # Acquire the campaign first, independent of the planner's join order.
        # The full admission predicate is checked again after the wait.
        owner = db.execute(
            """SELECT c.name FROM arc_mcp_turn m
            JOIN arc_workspace s USING(attempt) JOIN arc_work w USING(operation)
            JOIN arc_campaign c ON c.name=w.campaign
            WHERE m.token_hash=%s AND m.expires>clock_timestamp()
            FOR NO KEY UPDATE OF c""",
            (digest(token.encode()),),
        ).fetchone()
        if not owner:
            return {"error": "turn inactive"}
        turn = research_turn(db, token, lock=True)
        if not turn or (
            original
            and any(
                turn[k] != original[k] for k in original if k not in ("calls", "bytes")
            )
        ):
            return {"error": "turn inactive"}
        from .. import agent_env, egress
        from ..secret_filter import contains

        if body in ({"ready": True}, {"ready": True, "environment": True}):

            require(
                turn["role"] in ("worker", "mastermind") and not turn["cancel_reason"]
            )
            values = agent_env.resolve(db, turn["campaign"])
            hosts = turn["external_hosts"]
            require(bool(values or hosts) == bool(body.get("environment")))
            if hosts:
                values["HTTPS_PROXY"] = (
                    "http://arc:"
                    + egress.ticket(hosts, turn["attempt"])
                    + "@arc-provider:3128"
                )
            return {
                **({"environment": values, "hosts": hosts} if values else {}),
                "ready": True,
                "contract": registry.contract(),
            }
        if agent_env.enabled():
            values = agent_env.resolve(db, turn["campaign"])
            if contains(body, values) or (
                set(body) == {"outputs"}
                and contains(body["outputs"], values, binary=True)
            ):
                return {"error": "Remove secret values from tool data."}
        if set(body) == {"outputs"}:
            return artifacts.upload(db, turn, body["outputs"])
        require(set(body) == {"name", "arguments"} and len(encode(body)) <= 65536)
        if turn["calls"] >= 128 or turn["bytes"] >= 1024 * 1024:
            return {"error": "turn tool budget exhausted"}
        try:
            with db.transaction():
                result = (
                    page
                    if original
                    else operations.invoke(db, turn, body["name"], body["arguments"])
                )
                if len(encode(result)) > min(32768, 1024 * 1024 - turn["bytes"]):
                    raise ValueError("oversize")
        except (KeyError, ValueError, TypeError, OverflowError, AttributeError):
            result = {"error": "invalid request or inaccessible record"}
        db.execute(
            "UPDATE arc_mcp_turn SET calls=calls+1,bytes=bytes+%s WHERE attempt=%s",
            (len(encode(result)), turn["attempt"]),
        )
        name = body.get("name")

        # Only retain verified object IDs and a digest of the caller-supplied ID.
        args = body.get("arguments")
        request = args.get("request_id") if isinstance(args, dict) else None
        ids = set()
        if "error" not in result:
            ids.update(
                args[k]
                for k in (
                    "id",
                    "node",
                    "report_id",
                    "left",
                    "right",
                    "implementation",
                    "proposal_id",
                    "measurement",
                    "evaluator",
                    "target",
                )
                if k in args
            )
            for field in ("artifact_ids", "depends_on", "hypothesis_ids", "combine"):
                ids.update(args.get(field, []))
            ids.update(args.get("escalation", {}).get("affects", []))
            ids.update(link["target"] for link in args.get("links", []))
            if "id" in result:
                ids.add(result["id"])
            for key in ("items", "matches", "files"):
                ids.update(row["id"] for row in result.get(key, []))
        db.execute(
            """INSERT INTO arc_mcp_call(attempt,ordinal,tool,failed,bytes,request_hash,reference_ids)
            VALUES (%s,%s,%s,%s,%s,%s,%s)""",
            (
                turn["attempt"],
                turn["calls"] + 1,
                name if isinstance(name, str) and name in registry.TOOLS else "invalid",
                "error" in result,
                len(encode(result)),
                digest(encode(request)) if isinstance(request, str) else None,
                sorted(ids),
            ),
        )
        return result


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        try:
            require(self.path == "/turn" and "Transfer-Encoding" not in self.headers)
            size = int(self.headers["Content-Length"])
            require(0 < size <= 6 << 20)
            auth = self.headers.get("Authorization", "")
            require(auth.startswith("Bearer "))
            data = json.loads(self.rfile.read(size))
            require(type(data) is dict)
            with connect() as db:
                raw = encode(call(db, auth[7:], data))
        except (ValueError, TypeError, RecursionError):
            return self.send_error(400)
        except Exception as exc:
            LOG.warning("Turn API failed (%s)", type(exc).__name__)
            return self.send_error(503)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class Server(ThreadingHTTPServer):
    def get_request(self):
        sock, addr = super().get_request()
        sock.settimeout(10)
        return (
            self.tls.wrap_socket(sock, server_side=True, do_handshake_on_connect=False),
            addr,
        )


def start():
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_3
    tls.load_cert_chain(CERTS / "tls.crt", CERTS / "tls.key")
    server = Server(("0.0.0.0", 8446), Handler)
    server.tls = tls
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
