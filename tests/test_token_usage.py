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
                commission, "brief", return_value="fixture"), patch.object(commission.launcher, "preflight"), patch("builtins.print") as out:
            commission.main()
        report = json.loads(out.call_args.args[0])
        self.assertEqual(report["state"], "token limit reached")
        self.assertEqual(report["planner_calls"], 0)

    def commission_run(self, base, state, flags, planner):
        argv = ["commission", str(base), str(state), *map(str, flags)]
        with patch.object(sys, "argv", argv), patch.object(
            commission, "brief", return_value="fixture"
        ), patch.object(commission.launcher, "preflight"), patch.object(commission, "plan", side_effect=planner), patch(
            "builtins.print"
        ) as out:
            commission.main()
        return json.loads(out.call_args.args[0])

    def test_cli_continuations_share_quota_and_receipts(self):
        first, second = self.root / "first", self.root / "second"

        def planner(packet, account):
            turn = packet["turn"]
            choice = "review" if turn <= 5 else "stop"
            receipt = {"thread": f"first-{turn}", "usage": usage()}
            account(receipt)
            account(receipt)
            return dict(choice=choice, rationale="analysis", alternatives="stop",
                        prediction="effect"), receipt

        budget = 7 * 48
        report = self.commission_run(self.root, first, ["--token-limit", budget], planner)
        self.assertEqual((report["planner_calls"], report["experiments"]), (6, 0))
        self.assertEqual(report["codex_usage"]["known_tokens"], 288)
        prior = ["--continuation", first / "loop.db"]

        def review(packet, account):
            return dict(choice="review", rationale="analysis", alternatives="stop",
                        prediction="effect"), {"thread": "second", "usage": usage()}

        next_report = self.commission_run(self.root, second, prior, review)
        self.assertEqual(next_report["planner_calls"], 1)
        self.assertEqual(next_report["codex_usage"]["known_tokens"], budget)
        self.assertEqual(next_report["state"], "token limit reached")
        self.assertEqual(self.commission_run(self.root, second, prior, None), next_report)
        exhausted = self.commission_run(self.root, self.root / "third",
                                        ["--continuation", second / "loop.db"], None)
        self.assertEqual(exhausted["planner_calls"], 0)
        with self.assertRaisesRegex(ValueError, "saved campaign budget"):
            self.commission_run(self.root, self.root / "changed", ["--token-limit", 999], None)
        other = self.root / "other-base"
        other.mkdir()
        with self.assertRaisesRegex(ValueError, "different campaign"):
            self.commission_run(other, other / "foreign", ["--token-limit", budget, *prior], None)
        separate = self.commission_run(other, other / "own",
                                       ["--emergency-max-calls", 1, "--token-limit", budget], planner)
        self.assertEqual(separate["state"], "emergency call limit reached")
        self.assertNotEqual(separate["campaign_id"], report["campaign_id"])

    def test_serial_trial_budget_and_replay(self):
        def choose(key, thread):
            return dict(choice=key,rationale="request details",alternatives="stop",prediction="expected outcome"), {"thread":thread,"usage":usage()}
        first=self.root/"seed"
        self.commission_run(self.root,first,["--token-limit",2000],lambda *_:choose("stop","seed"))
        for i,limit in enumerate((1,3)):
            state=self.root/f"trial{i}"
            flags=["--continuation",first/"loop.db","--continuation-trials",limit,"--emergency-max-calls",5]
            observed=[]
            def planner(packet, account):
                self.assertEqual(packet["commission"]["remaining_trial_slots"],limit-len(observed))
                self.assertIn(f"{limit} serial trials max",packet["commission"]["bounds"])
                observed.append(list(packet["available"]))
                key=next(iter(packet["available"]),"stop")
                return choose(key,f"{i}-{len(observed)}")
            with patch.object(commission,"dispatch",return_value=({"raw":1},{"count":1})):
                report=self.commission_run(self.root,state,flags,planner)
            self.assertEqual((report["trial_limit"],report["experiments"]),(limit,limit))
            self.assertEqual(observed[-1],[])
            self.assertEqual(self.commission_run(self.root,state,flags,None),report)
            with self.assertRaisesRegex(ValueError,"predecessor already bound"):
                self.commission_run(self.root,self.root/f"fork{i}",flags,None)
            first=state

    def test_unresolved_receipt_blocks_next_directory(self):
        first = self.root / "first"
        def unknown(packet, account):
            return dict(choice="stop", rationale="analysis", alternatives="review",
                        prediction="effect"), {}
        report = self.commission_run(self.root, first, ["--token-limit", 100], unknown)
        self.assertEqual(report["codex_usage"]["unknown_attempts"], 1)
        with self.assertRaisesRegex(RuntimeError, "unknown Codex usage"):
            self.commission_run(self.root, self.root / "second",
                                ["--continuation", first / "loop.db"], None)

    def test_campaign_writer_lock_across_processes(self):
        import subprocess
        parent = self.root / "first"
        def examine_lock(packet, account):
            argv = [sys.executable, "-m", "campaigns.jev.commission", str(self.root),
                    str(self.root / "competing")]
            blocked = subprocess.run(argv, capture_output=True, text=True, timeout=10)
            self.assertIn("BlockingIOError", blocked.stderr)
            return dict(choice="stop", rationale="done", alternatives="review",
                        prediction="effect"), {"thread": "first", "usage": usage()}
        self.commission_run(self.root, parent, ["--token-limit", 100], examine_lock)

    def test_timeout_uses_only_unambiguous_terminal_receipts(self):
        import subprocess

        started = dict(type="thread.started", thread_id="thread")
        end = dict(type="turn.completed", usage=usage())
        def lines(*events):
            return b"".join(json.dumps(e).encode() + b"\n" for e in events)

        for index, (output, known) in enumerate([
            (lines(started, end, end), 48),
            (lines(started), 0),
            (lines(started) + b'{"type":"turn.completed","usage":', 0),
            (lines(started, dict(end, usage={"input_tokens": 10})), 0),
            (lines(started, end, dict(end, usage=usage(60))), 0),
            (lines(started, end, dict(type="turn.started")), 0),
        ]):
            with self.subTest(index=index):
                db = sqlite3.connect(":memory:")
                self.addCleanup(db.close)
                ledger.initialize(db)
                ledger.reserve(db, "op", 48)
                def account(receipt):
                    ledger.observe(db, "op", receipt.get("thread"), receipt.get("usage"))
                timeout = subprocess.TimeoutExpired("preflight", 350, output=output)
                with patch.object(commission.launcher, "execute", side_effect=timeout):
                    for _ in range(2):
                        with self.assertRaises(subprocess.TimeoutExpired):
                            commission.plan({}, account)
                self.assertEqual(ledger.summary(db), dict(known_tokens=known,
                                                         unknown_attempts=int(not known)))
                if known:
                    self.assertFalse(ledger.reserve(db, "next", 48))
                else:
                    with self.assertRaisesRegex(RuntimeError, "unknown"):
                        ledger.reserve(db, "next", 48)

    def test_december_bootstrap_requires_both_pins_and_a_new_meter(self):
        from arc_lab.bounded_loop import digest, encode
        prior = self.root / "prior.db"
        saved = {"original_sha256": commission.ORIGINAL, "brief": "fixture",
                 "bounds": "sealed", "prior_report": {"results": [{"choice": "bm25"}]},
                 "prior_second_report": {"results": [{"choice": "scan"}]}}
        start = encode({"commission": saved})
        final = encode({"results": [{"choice": "composition"}]})
        with sqlite3.connect(prior) as db:
            db.execute("CREATE TABLE loop_events(kind,payload,sha)")
            db.executemany("INSERT INTO loop_events VALUES(?,?,?)",
                           [(k, b, digest(b)) for k, b in (("start", start), ("finished", final))])
        flags = ["--continuation", prior, "--token-limit", 0]
        with patch.object(commission, "DEC3_REPORT", digest(final)):
            with self.assertRaisesRegex(ValueError, "unverified December commission"):
                self.commission_run(self.root, self.root / "first", flags, None)
            self.assertFalse((self.root / "codex-campaign.sqlite3").exists())
            with patch.object(commission, "DEC3_START", digest(start)):
                report = self.commission_run(self.root, self.root / "first", flags, None)
                self.assertFalse(report["token_metering"]["historical_tokens_included"])
                self.assertEqual(report["token_metering"]["begins_after_report"], digest(final))
                with self.assertRaisesRegex(ValueError, "existing meter"):
                    self.commission_run(self.root, self.root / "duplicate", flags, None)
                other = self.root / "other"
                other.mkdir()
                self.commission_run(other, other / "before", ["--token-limit", 0], None)
                with self.assertRaisesRegex(ValueError, "existing meter"):
                    self.commission_run(other, other / "after", flags, None)
