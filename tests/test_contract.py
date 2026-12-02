import concurrent.futures
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from arc_lab.core import Lab
from arc_lab.gateway import server, call
from arc_lab.sessions import plan_session


class Contracts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.l = Lab(self.tmp.name)
        self.addCleanup(self.l.db.close)
        self.c = self.new()

    def new(self):
        c = self.l.create(b"# Synthetic test", "lookup")
        self.l.configure(c, "lookup", 2, "mock")
        self.l.action(c, "approve", self.l.verify(c))
        return c

    def test_race_idempotency_and_recovery(self):
        def reserve(method):
            lab = Lab(self.tmp.name)
            try:
                return lab.submit(self.c, method, "mock")
            except ValueError:
                return None
            finally:
                lab.db.close()

        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            ids = list(pool.map(reserve, ["index", "constant"]))
        self.assertEqual(sum(bool(i) for i in ids), 1)
        j = next(i for i in ids if i)
        self.assertEqual(self.l.submit(self.c, self.l.job(j)["method"], "mock"), j)
        self.l.db.execute("UPDATE jobs SET state='evaluating',lease=0 WHERE id=?", (j,))
        self.l.recover()
        self.assertEqual(self.l.job(j)["state"], "blocked")
        self.assertEqual(self.l.run(self.c)["state"], "blocked")
        self.assertEqual(len(self.l.report(self.c)["jobs"]), 1)

    def test_invalid_arguments_and_integrity(self):
        with self.assertRaises(ValueError):
            call(self.l, self.c, "submit", {"command": "true"})
        j = self.l.submit(self.c, "index", "mock")
        with self.assertRaises(ValueError):
            call(self.l, self.new(), "status", {"job": j})
        r = self.l.execute(j)
        self.l.db.execute("DELETE FROM blobs WHERE hash=?", (r["artifact"],))
        with self.assertRaisesRegex(ValueError, "missing"):
            call(self.l, self.c, "result", {"job": j})

    def test_mock_http_lost_response(self):
        token = "t" * 32
        api = server(self.tmp.name, self.c, token, 0)
        thread = threading.Thread(target=api.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(api.server_close)
        self.addCleanup(api.shutdown)

        def post(op, args, auth=token):
            req = urllib.request.Request(
                f"http://127.0.0.1:{api.server_port}/v1/{op}",
                data=json.dumps(args).encode(),
                headers={"Authorization": "Bearer " + auth},
            )
            with urllib.request.urlopen(req, timeout=3) as response:
                return json.load(response)

        with self.assertRaises(urllib.error.HTTPError) as err:
            post("check", {"method": "index"}, "wrong")
        self.assertEqual(err.exception.code, 403)
        self.assertEqual(post("check", {"method": "index"})["trial_units"], 1)
        self.assertEqual(post("usage", {})["trial_units_charged"], 0)
        j = post("submit", {"method": "index"})["job"]
        self.assertEqual(post("submit", {"method": "index"})["job"], j)
        self.l.execute(j)
        self.assertEqual(post("status", {"job": j})["state"], "completed")
        self.assertEqual(
            post("result", {"job": j})["measurement"]["plan"]["candidate"], "index"
        )
        self.assertEqual(post("usage", {})["trial_units_charged"], 1)

    def test_offline_codex(self):
        from types import SimpleNamespace

        args = ({}, "test-model", "low", Path("schema.json"), 1)
        with self.assertRaises(PermissionError):
            plan_session(*args)
        events = [
            {
                "type": "item.completed",
                "item": {
                    "type": "agent_message",
                    "text": json.dumps(
                        {"candidate": "index", "rationale": "less work"}
                    ),
                },
            },
            {"type": "turn.completed"},
        ]

        def transport(*a, **kw):
            return SimpleNamespace(
                returncode=0, stdout="\n".join(map(json.dumps, events))
            )

        self.assertEqual(
            plan_session(*args, transport=transport)["proposal"]["candidate"], "index"
        )
        for text in ("{}", "bad", '{"type":"turn.failed"}'):
            with self.assertRaises(ValueError):
                plan_session(
                    *args,
                    transport=lambda *a, **kw: SimpleNamespace(
                        returncode=0, stdout=text
                    ),
                )

        def timeout(*a, **kw):
            raise subprocess.TimeoutExpired("codex", 1)

        with self.assertRaises(ValueError):
            plan_session(*args, transport=timeout)

    def test_evaluator_pin_and_stop(self):
        j = self.l.submit(self.c, "index", "mock")
        self.l.action(self.c, "stop")
        self.assertEqual(self.l.job(j)["state"], "cancelled")
        c = self.new()
        h = self.l.manifest(c)["evaluator"]
        self.l.db.execute("UPDATE blobs SET data=? WHERE hash=?", (b"tampered", h))
        with self.assertRaises(ValueError):
            self.l.submit(c, "index", "mock")
