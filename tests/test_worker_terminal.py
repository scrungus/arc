import sqlite3
import unittest
from unittest.mock import patch
from arc_lab import token_usage, limit_policy
from campaigns.jev import recover_worker


class WorkerTerminal(unittest.TestCase):
    def test_failure_and_replay(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        token_usage.initialize(db)
        limit_policy.configure(db, "soft", 100)
        def reserve(op, role, task=None):
            token_usage.reserve(db, op, 100, profile=dict(role=role, requested_model=None, requested_effort=None), task_id=task)
        def settle(op):
            token_usage.observe(db, op, op, dict(input_tokens=40, output_tokens=15))
        reserve("m", "mastermind")
        settle("m")
        choice = "worker:jev-cli-arity"
        self.assertTrue(limit_policy.begin(db, "m", choice, None, 100))
        reserve("w", "worker", "m")
        proof = ("w", "a"*64, "b"*64, "invalid Rust argument guard")
        with self.assertRaisesRegex(ValueError, "unresolved"):
            limit_policy.reject_worker(db, "m", choice, *proof)
        settle("w")
        for task, key in [("other", choice), ("m", "other")]:
            with self.assertRaises(ValueError):
                limit_policy.reject_worker(db, task, key, *proof)
        for result in ("failed", "already failed"):
            self.assertEqual(limit_policy.reject_worker(db, "m", choice, *proof), result)
        self.assertIsNone(limit_policy.active(db))
        self.assertEqual(token_usage.summary(db), dict(known_tokens=110, unknown_attempts=0))
        self.assertEqual(db.execute("select evidence,finished from limit_tasks").fetchone(), (None,1))
        self.assertFalse(token_usage.reserve(db, "another", 100))

    def test_live_child_blocks(self):
        with patch.object(recover_worker.Path, "glob", return_value=[]), patch.object(recover_worker.subprocess, "check_output", return_value="arc-jev-eval-running\n"):
            with self.assertRaisesRegex(ValueError, "container present"):
                recover_worker.terminated()

    def test_rejected_product_commission_replays_without_call(self):
        import contextlib
        import io
        import json
        from pathlib import Path
        import sys
        import tempfile
        from campaigns.jev import commission, product_worker
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            state = base / "tranche"
            flags = ["commission", tmp, str(state), "--worker-only", "--enable-worker-task", "jev-cli-arity",
                     "--token-limit", "100", "--token-limit-mode", "soft"]
            def invoke(packet, account, profile=None):
                role = "worker" if profile else "mastermind"
                receipt = dict(thread=role, usage=dict(input_tokens=40, output_tokens=15), output_sha="f"*64)
                account(receipt)
                answer = {"choice":"worker:jev-cli-arity","rationale":"fixture","prediction":"reject extras","alternatives":"stop"} if profile is None else {"path":"../forbidden"}
                return answer, receipt
            with patch.object(sys, "argv", flags), patch.object(commission, "brief", return_value="fixture"), patch.object(product_worker, "sources", return_value={product_worker.PATH:b"fixture"}), patch.object(commission.launcher, "preflight"), patch.object(commission, "plan", side_effect=invoke) as transport:
                for _ in range(2):
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        commission.main()
                    report = json.loads(out.getvalue())
                    self.assertEqual(report["state"], "worker artifact rejected")
                    self.assertEqual(report["results"], [])
                    self.assertEqual(report["codex_usage"]["known_tokens"], 110)
                    self.assertEqual(transport.call_count, 2)
            # Reconstruct the older serialized failure format in this disposable fixture only.
            state = state.rename(base / "metered-42-worker")
            journal = state / "delegated-jev-cli-arity/worker.jsonl"
            records = journal.read_bytes().splitlines(True)
            journal.write_bytes(b"".join(records[:2]) + b'{"state":"failed","reason":"ValueError"}\n')
            import hashlib
            pin = hashlib.sha256(journal.read_bytes()).hexdigest()
            with contextlib.closing(sqlite3.connect(state / "loop.db")) as db, db:
                db.execute("delete from loop_events where kind in ('worker_failed','finished')")
            with contextlib.closing(sqlite3.connect(base / "codex-campaign.sqlite3")) as db, db:
                db.execute("delete from worker_failures")
                db.execute("update limit_tasks set finished=0")
            with patch.object(recover_worker, "terminated"):
                with self.assertRaisesRegex(ValueError, "proof mismatch"):
                    recover_worker.recover(base, "0"*64)
                for expected in ("failed", "already failed"):
                    self.assertEqual(recover_worker.recover(base, pin), expected)
