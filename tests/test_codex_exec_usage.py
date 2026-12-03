"""Exercise the real CLI against a loopback Responses fixture with no login."""
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from arc_lab.token_usage import exec_receipt


class ResponsesFixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        if getattr(self.server, "interrupt_once", False):
            self.server.interrupt_once = False
            body = b'data: {"type":"response.created","response":{"id":"partial"}}\n\n'
            self.send_response(200)
            self.send_header("Content-Type","text/event-stream")
            self.send_header("Content-Length",str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        item = dict(id="msg", type="message", role="assistant",
                    content=[dict(type="output_text", text="ok")])
        usage = dict(input_tokens=37, output_tokens=11, total_tokens=48,
                     input_tokens_details=dict(cached_tokens=9),
                     output_tokens_details=dict(reasoning_tokens=4))
        events = [
            dict(type="response.created", response=dict(id="resp")),
            dict(type="response.output_item.done", output_index=0, item=item),
            dict(type="response.completed", response=dict(
                id="resp", status="completed", output=[item], usage=usage)),
        ]
        body = "".join(f"data: {json.dumps(e)}\n\n" for e in events).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@unittest.skipUnless(shutil.which("codex"), "Codex CLI unavailable")
class CodexExecUsage(unittest.TestCase):
    def test_recovered_stream_settles_once(self):
        from arc_lab import token_usage
        from arc_lab.codex_inference import usage
        import sqlite3
        import contextlib
        with HTTPServer(("127.0.0.1",0), ResponsesFixture) as server, tempfile.TemporaryDirectory() as home:
            server.interrupt_once = True
            threading.Thread(target=server.serve_forever,daemon=True).start()
            result = subprocess.run(["codex","-c",'model_provider="fixture"',"-c",
                'model_providers.fixture.name="fixture"',"-c",
                f'model_providers.fixture.base_url="http://127.0.0.1:{server.server_port}/v1"',"-c",
                'model_providers.fixture.wire_api="responses"',"exec","--ephemeral",
                "--skip-git-repo-check","--json","Reply ok"], cwd=home,
                env={"PATH":os.environ["PATH"],"HOME":home,"CODEX_HOME":home},
                capture_output=True,timeout=40,check=True)
            events = [json.loads(line) for line in result.stdout.splitlines()]
            server.shutdown()
        self.assertIn("error",[e["type"] for e in events])
        receipt = usage(events,successful_exit=result.returncode == 0)
        self.assertEqual(receipt.counters["input_tokens"],37)
        with contextlib.closing(sqlite3.connect(":memory:")) as db:
            token_usage.initialize(db)
            token_usage.reserve(db,"fixture-op",48)
            for _ in range(2):
                self.assertTrue(token_usage.observe(db,"fixture-op",receipt.receipt_id,receipt.counters))
            self.assertEqual(token_usage.summary(db),dict(known_tokens=48,unknown_attempts=0))
        self.assertFalse(exec_receipt(events))
        for bad in (events[:-1], events+[{"type":"error","message":"late"}],
                    events[:-1]+[{"type":"turn.failed"},events[-1]],
                    events+[dict(events[-1],usage={"input_tokens":1})]):
            self.assertFalse(exec_receipt(bad,successful_exit=True))
        self.assertIsNone(usage(events[:-1]+[{"type":"turn.completed"}],successful_exit=True).counters)

    def test_thread_total_restored_on_resume(self):
        with HTTPServer(("127.0.0.1", 0), ResponsesFixture) as server, tempfile.TemporaryDirectory() as home:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            args = ["codex", "-c", 'model_provider="fixture"',
                    "-c", 'model_providers.fixture.name="fixture"',
                    "-c", f'model_providers.fixture.base_url="http://127.0.0.1:{server.server_port}/v1"',
                    "-c", 'model_providers.fixture.wire_api="responses"', "exec"]
            receipts = []
            try:
                for mode in ([], ["resume", "--last"]):
                    result = subprocess.run(
                        args + mode + ["--skip-git-repo-check", "--json", "Reply ok"],
                        cwd=home, env={"PATH": os.environ["PATH"], "HOME": home,
                                       "CODEX_HOME": home, "LANG": "C.UTF-8"},
                        capture_output=True, timeout=35, check=True,
                    )
                    receipts.append(exec_receipt(list(map(json.loads, result.stdout.splitlines()))))
            finally:
                server.shutdown()
        self.assertEqual(receipts[0]["thread"], receipts[1]["thread"])
        for multiplier, receipt in enumerate(receipts, 1):
            for key, count in dict(input_tokens=37, output_tokens=11, cached_input_tokens=9,
                                   reasoning_output_tokens=4).items():
                self.assertEqual(receipt["usage"][key], count * multiplier)
