import contextlib
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from arc_lab.inference import Failure, Request, Result, Usage, invoke, validate
from arc_lab import token_usage
from campaigns.jev import commission
from campaigns.jev.fixture_inference import Fixture


class Inference(unittest.TestCase):
    def test_authority_and_cancellation(self):
        backend = Fixture()
        request = Request("worker", {}, "artifact-json")
        with patch.object(backend, "infer") as run:
            for changes in (
                dict(tools=("shell",)),
                dict(workspace="write"),
                dict(effort="high"),
                dict(output_contract="executable"),
                dict(timeout_seconds=0),
                dict(version=2),
            ):
                with self.assertRaises(ValueError):
                    validate(backend, replace(request, **changes))
            with self.assertRaisesRegex(Failure, "cancelled_before_launch"):
                invoke(backend, replace(request, cancelled=True), Mock(), {})
            run.assert_not_called()

    def test_partial_failure_and_completed_usage(self):
        request = Request(
            "mastermind", {}, "decision-json", operation_id="controller-op"
        )
        for final in (True, False):
            with contextlib.closing(sqlite3.connect(":memory:")) as db:
                token_usage.initialize(db)
                token_usage.reserve(db, "controller-op", 50)

                def account(receipt):
                    return token_usage.observe(
                        db, "controller-op", receipt.get("thread"), receipt.get("usage")
                    )

                adapter = Fixture()
                usage = Usage(
                    counters={
                        "input_tokens": 8,
                        "output_tokens": 2,
                        "cached_input_tokens": 3,
                    },
                    final=final,
                )
                with patch.object(
                    adapter, "infer", side_effect=Failure("deadline", usage)
                ) as call:
                    with self.assertRaisesRegex(Failure, "deadline"):
                        invoke(adapter, request, account, {})
                    call.assert_called_once()
                if final:
                    # Same terminal observation can be redelivered without launching a new call.
                    account({"thread": "controller-op", "usage": usage.counters})
                self.assertEqual(
                    token_usage.summary(db),
                    dict(
                        known_tokens=10 if final else 0,
                        unknown_attempts=0 if final else 1,
                    ),
                )

    def test_explicit_zero_requires_final_adapter_evidence(self):
        request = Request("mastermind", {}, "decision-json", operation_id="operation")
        counters = dict(input_tokens=0, output_tokens=0)
        backend = Fixture()
        output = Result({}, Usage(counters=counters), commission.digest(b"{}"))
        with patch.object(backend, "infer", return_value=output):
            _, receipt = invoke(backend, request, Mock(), {})
        self.assertEqual(token_usage.counts(receipt["usage"]), (0, 0))
        from arc_lab.codex_inference import usage

        events = [
            {"type": "thread.started", "thread_id": "t"},
            {"type": "turn.completed", "usage": counters},
        ]
        self.assertIsNone(usage(events).counters)
        counters["arc_verified_zero"] = True
        self.assertIsNone(usage(events).counters)

    def test_unsupported_capability_before_campaign_reservation(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            config = base / "roles.json"
            config.write_text(json.dumps({"worker": {"effort": "low"}}))
            argv = [
                "commission",
                tmp,
                str(base / "state"),
                "--role-config",
                str(config),
                "--worker-backend",
                "fixture",
                "--token-limit",
                "10",
            ]
            with (
                patch.object(sys, "argv", argv),
                self.assertRaisesRegex(ValueError, "unsupported inference"),
            ):
                commission.main()
            self.assertFalse((base / "codex-campaign.sqlite3").exists())

    def test_mixed_compact_substitution_and_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            argv = [
                "commission",
                tmp,
                str(base / "tranche"),
                "--compact-handoff",
                "--enable-worker-task",
                "rank-key",
                "--token-limit",
                "20",
                "--mastermind-backend",
                "fixture",
                "--worker-backend",
                "fixture",
            ]
            with (
                patch.object(sys, "argv", argv),
                patch.object(commission, "brief", return_value="fixture"),
                patch.object(
                    commission.launcher,
                    "execute",
                    side_effect=AssertionError("external launch"),
                ),
                patch.object(
                    commission.launcher,
                    "probe",
                    side_effect=AssertionError("external preflight"),
                ),
            ):
                for _ in range(2):
                    with contextlib.redirect_stdout(io.StringIO()) as out:
                        commission.main()
                    report = json.loads(out.getvalue())
                    self.assertEqual(
                        report["codex_usage"],
                        {"known_tokens": 12, "unknown_attempts": 0},
                    )
                    self.assertEqual(report["results"][0]["choice"], "worker:rank-key")
            with contextlib.closing(
                sqlite3.connect(base / "codex-campaign.sqlite3")
            ) as db:
                self.assertEqual(
                    db.execute("select count(*) from codex_attempts").fetchone(), (3,)
                )

    @unittest.skipUnless(
        os.getenv("ARC_RUN_PRODUCT_FIXTURE") == "1", "offline Rust evaluator required"
    )
    def test_async_compact_fixture_patch(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            assets = commission.ROOT / "campaigns/jev"
            argv = [
                "commission",
                tmp,
                str(base / "state"),
                "--compact-handoff",
                "--worker-only",
                "--token-limit",
                "500000",
                "--mastermind-backend",
                "fixture",
                "--worker-backend",
                "fixture",
            ]
            for option, name in [
                ("async-policy", "async-policy.json"),
                ("worker-catalog", "worker-catalog.json"),
            ]:
                source = assets / name
                argv.extend(
                    [
                        "--" + option,
                        str(source),
                        "--" + option + "-sha256",
                        commission.digest(source.read_bytes()),
                    ]
                )
            with (
                patch.object(sys, "argv", argv),
                patch.object(commission, "brief", return_value="fixture"),
                patch.object(
                    commission.launcher,
                    "execute",
                    side_effect=AssertionError("provider launch"),
                ),
            ):
                for _ in range(2):
                    with contextlib.redirect_stdout(io.StringIO()) as out:
                        commission.main()
                    result = json.loads(out.getvalue())
                    self.assertEqual([e["state"] for e in result["events"]], ["passed"])
                    event = result["events"][0]
                    self.assertEqual(
                        event["patch_sha256"],
                        commission.digest(
                            (
                                base / "state" / event["job_id"] / "candidate.patch"
                            ).read_bytes()
                        ),
                    )
                    self.assertEqual(
                        result["codex_usage"]["known_tokens"],
                        4 * (result["planner_calls"] + 1),
                    )
