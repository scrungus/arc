import concurrent.futures
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

from arc_lab import token_usage as ledger
from arc_lab.bounded_loop import run
from campaigns.jev import commission


def usage(incoming=37, outgoing=11):
    return dict(input_tokens=incoming, cached_input_tokens=9,
                output_tokens=outgoing, reasoning_output_tokens=4)


class TokenAccounting(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "loop.db"
        self.db = self.connect()
        self.addCleanup(self.db.close)
        ledger.initialize(self.db)

    def connect(self):
        return sqlite3.connect(self.path)

    def test_concurrent_admission_and_replayed_completion(self):
        def reserve(i):
            db = self.connect()
            try:
                return ledger.reserve(db, str(i), 48)
            except RuntimeError:
                return False
            finally:
                db.close()

        with concurrent.futures.ThreadPoolExecutor(4) as workers:
            winners = list(workers.map(reserve, range(4)))
        self.assertEqual(winners.count(True), 1)
        operation = str(winners.index(True))
        def record(_):
            db = self.connect()
            try:
                return ledger.observe(db, operation, "thread", usage())
            finally:
                db.close()
        with concurrent.futures.ThreadPoolExecutor(4) as workers:
            self.assertTrue(all(workers.map(record, range(4))))
        self.assertEqual(ledger.summary(self.db), dict(known_tokens=48, unknown_attempts=0))
        self.assertFalse(ledger.reserve(self.db, "over", 48))
        with self.assertRaisesRegex(ValueError, "conflicting"):
            ledger.observe(self.db, operation, "thread", usage(60))

    def test_resume_then_fresh_reattempt(self):
        ledger.reserve(self.db, "1")
        ledger.observe(self.db, "1", "thread", usage())
        ledger.reserve(self.db, "2", resume_thread="thread")
        self.assertFalse(ledger.observe(self.db, "2", "thread", usage()))
        ledger.observe(self.db, "2", "thread", usage(74, 22))
        ledger.reserve(self.db, "3")
        with self.assertRaisesRegex(ValueError, "reused"):
            ledger.observe(self.db, "3", "thread", usage())
        ledger.observe(self.db, "3", "retry-thread", usage())
        self.assertEqual(ledger.summary(self.db)["known_tokens"], 144)

    def test_partial_or_default_usage_after_crash(self):
        ledger.reserve(self.db, "1")
        reopened = self.connect()
        self.addCleanup(reopened.close)
        for invalid in (None, {}, {"input_tokens": 50}, usage(0, 0),
                        usage(True), usage(-1), usage(2)):
            self.assertFalse(ledger.observe(reopened, "1", "thread", invalid))
        self.assertEqual(ledger.summary(reopened)["unknown_attempts"], 1)
        with self.assertRaisesRegex(RuntimeError, "unknown"):
            ledger.reserve(reopened, "2", 500)

    def test_exec_duplicates_and_conflicting_stream(self):
        started = dict(type="thread.started", thread_id="thread")
        end = dict(type="turn.completed", usage=usage())
        self.assertEqual(ledger.exec_receipt([started, end, end])["usage"], usage())
        self.assertEqual(ledger.exec_receipt([started, end, dict(end, usage=usage(50))]), {})

    def test_limit_stops_next_turn_after_overshoot(self):
        def planner(packet):
            return dict(choice="A", rationale="test", alternatives="B", prediction="ok"), {
                "thread": "fresh", "usage": usage()}
        report = run(self.db, "brief", {"A": "test"}, planner, lambda _: ({}, 1), token_limit=10)
        self.assertEqual(report["state"], "token limit reached")
        self.assertEqual(report["planner_calls"], 1)
        self.assertEqual(report["codex_usage"]["known_tokens"], 48)
        self.assertEqual(run(self.db, "brief", {}, None, None), report)

    def test_commission_cli_zero_limit(self):
        state = self.root / "state"
        with patch.object(sys, "argv", ["commission", str(self.root), str(state),
                                       "--token-limit", "0"]), patch.object(
                commission, "brief", return_value="fixture"), patch("builtins.print") as out:
            commission.main()
        report = json.loads(out.call_args.args[0])
        self.assertEqual(report["state"], "token limit reached")
        self.assertEqual(report["planner_calls"], 0)
