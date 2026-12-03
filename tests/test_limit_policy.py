import contextlib
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from arc_lab import limit_policy, token_usage
from campaigns.jev import commission


class Policy(unittest.TestCase):
    def invoke(self, base, name, plan, *flags):
        with (
            patch.object(
                sys, "argv", ["commission", str(base), str(base / name), *flags]
            ),
            patch.object(commission, "brief", return_value="fixture"),
            patch.object(commission.launcher, "preflight"), patch.object(commission, "plan", side_effect=plan),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            commission.main()
        return json.loads(out.getvalue())

    def exercise(self, mode, limit, need):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            meter = base / "codex-campaign.sqlite3"
            with contextlib.closing(sqlite3.connect(meter)) as db:
                token_usage.campaign_scope(db, limit)
            flag = ("--set-token-limit-mode", mode)
            self.assertEqual(
                self.invoke(base, "unused", None, *flag)["known_tokens"], 0
            )
            self.assertFalse((base / "unused").exists())
            packets = []

            def planner(packet, account, profile=None):
                packets.append(packet)
                receipt = {
                    "thread": f"thread{len(packets)}",
                    "usage": {"input_tokens": 7, "output_tokens": 3},
                }
                account(receipt)
                account(receipt)
                if profile:
                    return {"expression": "(-score,doc_id)"}, receipt
                choice = "worker:rank-key" if len(packets) == 1 else "stop"
                answer = dict(
                    choice=choice,
                    rationale="fixture",
                    alternatives="stop",
                    prediction="effect",
                )
                if "task_id" in packet:
                    self.assertNotIn("available", packet)
                    self.assertEqual(packet["result"]["summary"]["verdict"], "passed")
                    # Deliberately violate closing instructions; no dispatch is allowed.
                    answer["choice"] = "rare3"
                if mode == "soft" and len(packets) == 1 and need:
                    answer["closing_reason"] = "interpret the verified ranking verdict"
                return answer, receipt

            flags = ("--enable-worker-task", "rank-key")
            result = self.invoke(base, "work", planner, *flags)
            self.assertEqual(self.invoke(base, "work", None, *flags), result)
            fresh = self.invoke(base, "other", None, *flags)
            self.assertEqual(fresh["planner_calls"], 0)
            self.assertEqual(result["codex_usage"]["known_tokens"], len(packets) * 10)
            with contextlib.closing(sqlite3.connect(meter)) as db:
                self.assertEqual(
                    db.execute("select count(*) from limit_policy_events").fetchone()[
                        0
                    ],
                    1,
                )
                if mode == "soft":
                    self.assertIsNone(limit_policy.active(db))
            return len(packets), result["experiments"]

    def test_exact_and_overshoot(self):
        for limit in (20, 19):
            self.assertEqual(self.exercise("hard", limit, False), (2, 1))
            self.assertEqual(self.exercise("soft", limit, False), (2, 1))
            self.assertEqual(self.exercise("soft", limit, True), (3, 1))
        for mode in ("hard", "soft"):
            self.assertEqual(self.exercise(mode, 10, False), (1, 0))

    def test_policy_only_cli_checks_original_budget_and_lock(self):
        import fcntl
        import os

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            report = self.invoke(
                base,
                "initial",
                None,
                "--token-limit",
                "0",
                "--token-limit-mode",
                "soft",
            )
            self.assertEqual(report["token_limit_mode"], "soft")
            with self.assertRaisesRegex(ValueError, "existing campaign budget"):
                self.invoke(
                    base,
                    "unused",
                    None,
                    "--set-token-limit-mode",
                    "hard",
                    "--token-limit",
                    "1",
                )
            fd = os.open(base, os.O_DIRECTORY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                with self.assertRaises(BlockingIOError):
                    self.invoke(base, "unused", None, "--set-token-limit-mode", "hard")
            finally:
                os.close(fd)
            with self.assertRaisesRegex(ValueError, "saved mode differs"):
                self.invoke(base, "other", None, "--token-limit-mode", "hard")
            receipt = self.invoke(
                base,
                "unused",
                None,
                "--set-token-limit-mode",
                "hard",
                "--token-limit",
                "0",
            )
            self.assertEqual(receipt["campaign_id"], report["campaign_id"])
            self.assertEqual(receipt["mode"], "hard")
            self.assertFalse((base / "unused").exists())

    def test_unknown_and_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "meter"
            with contextlib.closing(sqlite3.connect(path)) as db:
                token_usage.campaign_scope(db, 10)
                self.assertEqual(limit_policy.mode(db), "hard")
                limit_policy.configure(db, "soft", 10)
                self.assertTrue(limit_policy.begin(db, "task", "job", "evaluate", 10))
                self.assertTrue(token_usage.reserve(db, "worker", 10, task_id="task"))
            with contextlib.closing(sqlite3.connect(path)) as db:
                with self.assertRaisesRegex(RuntimeError, "unknown"):
                    token_usage.reserve(db, "x", 10)
                with self.assertRaises(RuntimeError):
                    limit_policy.configure(db, "hard", 10)
                token_usage.observe(
                    db, "worker", "w", {"input_tokens": 9, "output_tokens": 1}
                )
                self.assertTrue(limit_policy.verified(db, "task", "evidence", 10))
                kw = dict(
                    task_id="task",
                    closing=True,
                    profile={
                        "role": "mastermind",
                        "requested_model": None,
                        "requested_effort": None,
                    },
                )
                self.assertTrue(token_usage.reserve(db, "close", 10, **kw))
                token_usage.observe(
                    db, "close", "c", {"input_tokens": 9, "output_tokens": 1}
                )
                with self.assertRaises(ValueError):
                    token_usage.reserve(db, "again", 10, **kw)
                limit_policy.finish(db, "task")
                self.assertFalse(token_usage.reserve(db, "new", 10))
                self.assertEqual(
                    limit_policy.configure(db, "hard", 10)["known_tokens"], 20
                )
