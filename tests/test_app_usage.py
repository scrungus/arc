"""Exercise the real CLI against a loopback Responses fixture with no login."""

import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from arc_lab import app_turn
from arc_lab.controller.codex_server import Server
from arc_lab.token_usage import exec_receipt


class ResponsesFixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        request = self.rfile.read(int(self.headers["Content-Length"]))
        if getattr(self.server, "inspect_schema", False):
            self.server.format = json.loads(request)["text"]["format"]
        if getattr(self.server, "interrupt_once", False):
            self.server.interrupt_once = False
            body = b'data: {"type":"response.created","response":{"id":"partial"}}\n\n'
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        item = dict(
            id="msg",
            type="message",
            role="assistant",
            content=[
                dict(type="output_text", text=getattr(self.server, "answer", "ok"))
            ],
        )
        usage = dict(
            input_tokens=37,
            output_tokens=11,
            total_tokens=48,
            input_tokens_details=dict(cached_tokens=9),
            output_tokens_details=dict(reasoning_tokens=4),
        )
        events = [
            dict(type="response.created", response=dict(id="resp")),
            dict(type="response.output_item.done", output_index=0, item=item),
            dict(
                type="response.completed",
                response=dict(
                    id="resp", status="completed", output=[item], usage=usage
                ),
            ),
        ]
        body = "".join(f"data: {json.dumps(e)}\n\n" for e in events).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@unittest.skipUnless(shutil.which("codex"), "Codex CLI unavailable")
class AppUsage(unittest.TestCase):
    def setUp(self):
        self.server = self.enterContext(HTTPServer(("127.0.0.1", 0), ResponsesFixture))
        self.home = self.enterContext(tempfile.TemporaryDirectory())
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.args = [
            "codex",
            "-c",
            'model_provider="fixture"',
            "-c",
            'model_providers.fixture.name="fixture"',
            "-c",
            f'model_providers.fixture.base_url="http://127.0.0.1:{self.server.server_port}/v1"',
            "-c",
            'model_providers.fixture.wire_api="responses"',
        ]
        self.env = dict(PATH=os.environ["PATH"], HOME=self.home, CODEX_HOME=self.home)

    def test_recovered_stream_settles_once(self):
        import contextlib
        import sqlite3

        from arc_lab import token_usage
        from arc_lab.codex_inference import usage

        self.server.interrupt_once = True
        events, code = app_turn.run(
            self.args, "Reply ok", 40, cwd=self.home, env=self.env
        )
        self.assertEqual(code, 0)
        self.assertFalse(self.server.interrupt_once)
        receipt = usage(events, successful_exit=True)
        self.assertEqual(receipt.counters["input_tokens"], 37)
        with contextlib.closing(sqlite3.connect(":memory:")) as db:
            token_usage.initialize(db)
            token_usage.reserve(db, "fixture-op", 48)
            for _ in range(2):
                self.assertTrue(
                    token_usage.observe(
                        db, "fixture-op", receipt.receipt_id, receipt.counters
                    )
                )
            self.assertEqual(
                token_usage.summary(db), dict(known_tokens=48, unknown_attempts=0)
            )
        historical = (
            events[:2] + [dict(type="error", message="reconnecting")] + events[2:]
        )
        self.assertFalse(exec_receipt(historical))
        self.assertTrue(exec_receipt(historical, successful_exit=True))
        for bad in (
            events[:-1],
            events + [{"type": "error", "message": "late"}],
            events[:-1] + [{"type": "turn.failed"}, events[-1]],
            events + [dict(events[-1], usage={"input_tokens": 1})],
        ):
            self.assertFalse(exec_receipt(bad, successful_exit=True))
        self.assertIsNone(
            usage(
                events[:-1] + [{"type": "turn.completed"}], successful_exit=True
            ).counters
        )

    def test_warm_thread_receipts_are_deltas(self):
        with Server() as client:
            client.deadline = time.monotonic() + 60
            client.connect(self.args + ["app-server"], cwd=self.home, env=self.env)
            client.start_thread()
            first = client._reply("Reply ok")
            second = client._reply("Again")
            self.assertEqual(first["thread"], second["thread"])
            self.assertNotEqual(first["turn"], second["turn"])
            self.assertEqual(first["usage"], second["usage"])
            self.assertEqual(
                second["usage"],
                dict(
                    input_tokens=37,
                    output_tokens=11,
                    cached_input_tokens=9,
                    reasoning_output_tokens=4,
                ),
            )
            self.assertEqual(client.previous["inputTokens"], 74)

    def test_persisted_restart(self):
        from pathlib import Path
        from arc_lab.controller import turn_output

        for role in ("mastermind", "worker"):
            with self.subTest(role=role), Server() as client:
                client.deadline = time.monotonic() + 35
                client.connect(self.args + ["app-server"], cwd=self.home, env=self.env)
                client.start_thread(ephemeral=False)
                first = client._reply("B", schema=turn_output.schema(role))
                cp = dict(
                    total=client.previous, thread=client.thread, turn=first["turn"]
                )
                path = next(
                    Path(self.home).glob(
                        "sessions/**/rollout-*" + client.thread + ".jsonl"
                    )
                )
                for _ in range(50):
                    if "task_complete" in path.read_text():
                        break
                    time.sleep(0.03)
                history = path.read_bytes()
                from unittest.mock import patch
                from arc_lab.controller import continuity, session

                with patch.object(session, "PROFILE", Path(self.home) / "private"):
                    (Path(self.home) / "turns").mkdir(exist_ok=True)
                    spec = dict(
                        operation=role,
                        role=role,
                        packet=dict(history=dict(scope="test")),
                    )
                    # A new job has its own profile. Retain only this rollout.
                    for old in Path(self.home).glob("sessions/**/rollout-*.jsonl"):
                        if old != path:
                            old.unlink()
                    store = continuity.History(spec, "synthetic", self.home, [])
                    self.assertTrue(store.checkpoint(client, first))
            with Server() as child, tempfile.TemporaryDirectory() as home:
                new = Path(home) / path.relative_to(self.home)
                new.parent.mkdir(parents=True)
                new.write_bytes(history)
                child.deadline = time.monotonic() + 35
                child.connect(
                    self.args + ["app-server"],
                    cwd=self.home,
                    env=dict(self.env, CODEX_HOME=home),
                )
                child.resume(cp, new)
                second = child._reply("C", schema=turn_output.schema(role))
                self.assertEqual(second["usage"], first["usage"])
                self.assertEqual(child.previous["inputTokens"], 74)
                self.assertEqual(child.steps, [dict(usage=second["usage"], actions=[])])

    def test_isolated_fork_counters(self):
        # Protocol probe only. No credentials, leases, tools or real campaign.
        with Server() as client:
            client.deadline = time.monotonic() + 60
            client.connect(self.args + ["app-server"], cwd=self.home, env=self.env)
            client.start_thread(ephemeral=False)
            client._reply("Plan")
            client._reply("B")
            thread, baseline = client.thread, client.previous
            for ephemeral, prediction in ((True, False), (False, False), (True, True)):
                with self.subTest(ephemeral=ephemeral, prediction=prediction):
                    response = client._rpc(
                        "thread/fork",
                        threadId=thread,
                        ephemeral=ephemeral,
                        excludeTurns=True,
                        experimentalPredictionMode=prediction,
                    )
                    client.thread = response["thread"]["id"]
                    self.assertNotEqual(client.thread, thread)
                    client.previous = baseline
                    reply = client._reply("alternative")
                    self.assertEqual(reply["usage"]["input_tokens"], 37)
                    self.assertEqual(client.previous["inputTokens"], 111)
            client.thread, client.previous = thread, baseline
            self.assertEqual(client._reply("C")["usage"]["input_tokens"], 37)

    def test_final_schema_reaches_responses(self):
        from arc_lab.controller import turn_output

        self.server.inspect_schema = True
        for role, payload in [
            (
                "mastermind",
                dict(
                    decision="assess", report="No new work", sources=[], assignments=[]
                ),
            ),
            (
                "worker",
                dict(
                    report="Observed",
                    method="local",
                    checks="passed",
                    limitations="single run",
                    sources=[],
                    finding=None,
                ),
            ),
        ]:
            with self.subTest(role=role), Server() as client:
                self.server.answer = json.dumps(payload)
                client.deadline = time.monotonic() + 30
                client.connect(self.args + ["app-server"], cwd=self.home, env=self.env)
                client.start_thread()
                schema = turn_output.schema(role)
                reply = client._reply("Report", schema=schema)
                self.assertEqual(self.server.format["schema"], schema)
                record = dict(state=reply["state"], value=dict(report=reply["text"]))
                turn_output.extract(record, role)
                self.assertEqual(record["submission"], payload)
                self.assertEqual(len(client.steps), 1)
