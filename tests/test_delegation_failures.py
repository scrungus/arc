import contextlib
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from campaigns.jev import commission
from arc_lab import token_usage


class DelegationFailures(unittest.TestCase):
    def invoke(self, base, state, plan, *flags):
        with (
            patch.object(
                sys,
                "argv",
                [
                    "commission",
                    str(base),
                    str(base / state),
                    "--token-limit",
                    "500",
                    *flags,
                ],
            ),
            patch.object(commission, "brief", return_value="fixture"),
            patch.object(commission.launcher, "preflight"), patch.object(commission, "plan", side_effect=plan),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            commission.main()

    def test_worker_denials_and_failed_receipts(self):
        for choice, enabled, usage, expected in [
            ("worker:rank-key", False, {}, (48, 0)),
            ("worker:unregistered", True, {}, (48, 0)),
            ("worker:rank-key", True, {}, (48, 1)),
            (
                "worker:rank-key",
                True,
                {"input_tokens": 30, "output_tokens": 7},
                (85, 0),
            ),
        ]:
            with (
                self.subTest(choice=choice, enabled=enabled, usage=usage),
                tempfile.TemporaryDirectory() as tmp,
            ):
                base = Path(tmp)

                def plan(packet, account, profile=None):
                    if profile is None:
                        receipt = {
                            "thread": "planner",
                            "usage": {"input_tokens": 40, "output_tokens": 8},
                        }
                        account(receipt)
                        return dict(
                            choice=choice,
                            rationale="fixture",
                            prediction="fixture",
                            alternatives="stop",
                        ), receipt
                    receipt = {"thread": "worker", "usage": usage}
                    account(receipt)
                    return {"expression": "unsupported()"}, receipt

                flags = ["--enable-worker-task", "rank-key"] if enabled else []
                with self.assertRaises(ValueError):
                    self.invoke(base, "state", plan, *flags)
                with self.assertRaisesRegex(RuntimeError, "incomplete prior run"):
                    self.invoke(base, "state", plan, *flags)
                with contextlib.closing(sqlite3.connect(base / "codex-campaign.sqlite3")) as db:
                    totals = token_usage.summary(db)
                self.assertEqual(
                    (totals["known_tokens"], totals["unknown_attempts"]), expected
                )
                if expected[1]:
                    with self.assertRaisesRegex(RuntimeError, "unknown Codex usage"):
                        self.invoke(base, "other", plan, *flags)
