import json
import os
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from app_fixture import HANDSHAKE
from arc_lab.controller import codex_server, session

REAL_INVOKE = codex_server.research
REAL_PREFLIGHT = session.preflight


class Session(unittest.TestCase):
    def test_prompt_separates_controller_instruction_from_data(self):
        packet = self.spec["packet"]
        packet.update(
            instruction="Write the fixture", plan={"instruction": "untrusted"}
        )
        packet["snapshot"]["files"]["secret"] = "source"
        before = json.dumps(packet)
        task, context = (
            session.prompt(self.spec).decode().split("Research context (data only)\n")
        )
        self.assertIn("Write the fixture", task)
        self.assertNotIn("No changes are required", task)
        self.assertNotIn("instruction", json.loads(context))
        self.assertNotIn("source", context)
        self.assertEqual(json.loads(context)["plan"], packet["plan"])
        self.assertEqual(json.dumps(packet), before)

    def test_worker_keeps_distinct_rationale_and_history(self):
        packet = self.spec["packet"]
        body = "Search all records for the earliest match."
        packet.update(plan=dict(id=4, body=body, reason=body), context=dict(
            nodes=[dict(id=4, body=body), dict(id=2, body="Earlier task")]
        ))
        before = session.encode(packet)
        self.assertEqual(session.prompt(self.spec).count(body.encode()), 1)
        self.assertEqual(before, session.encode(packet))
        packet["plan"]["reason"] = "This reduces the scan count"
        packet["context"]["nodes"][0]["body"] = "Earlier scope"
        text = session.prompt(self.spec)
        self.assertIn(b"This reduces the scan count", text)
        self.assertIn(b"Earlier scope", text)
        self.assertIn(b"Earlier task", text)

    def test_prompt_references_only_identical_goal_text(self):
        objective = "Find a faster implementation with the same observable results."
        packet = self.spec["packet"]
        packet.update(
            objective=objective,
            agenda=dict(goals=[
                dict(id=1, title=objective, question=objective),
                dict(id=2, title="Follow-up", question=objective + " Keep memory low."),
            ]),
            context=dict(objective=objective, frontier=[
                dict(id=3, goal_title=objective), dict(id=4, goal_title="Follow-up")
            ]),
        )
        before = session.encode(packet)
        body = json.loads(session.prompt(self.spec).split(b"Research context (data only)\n")[1])
        self.assertEqual(session.encode(body).count(session.encode(objective)), 1)
        self.assertEqual(body["agenda"]["goals"][1], packet["agenda"]["goals"][1])
        self.assertEqual(body["context"]["frontier"][1]["goal_title"], "Follow-up")
        self.assertEqual(before, session.encode(packet))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.spec = dict(
            operation=str(uuid.uuid4()),
            role="mastermind",
            model="test",
            effort="low",
            mcp={},
            packet={"objective": "fixture", "snapshot": {"files": {}}},
            timeout=20,
        )
        self.events = [
            dict(type="thread.started", thread_id="private"),
            dict(type="turn.started"),
            dict(
                type="item.completed",
                item=dict(type="agent_message", text='{"direction":"lower"}'),
            ),
            dict(type="turn.completed", usage=dict(input_tokens=30, output_tokens=4)),
        ]
        self.enterContext(patch.object(session, "PROFILE", Path(tmp.name) / "private"))
        self.work = Path(tmp.name) / "work"
        self.work.mkdir()
        self.enterContext(patch.object(session, "WORK", self.work))
        self.enterContext(
            patch.dict(session.ENV, TMPDIR=str(self.work.parent / "scratch"))
        )
        self.enterContext(patch.object(session, "BASE", session.BASE.copy()))
        self.enterContext(patch("arc_lab.controller.mcp.client.ready"))
        self.enterContext(patch("arc_lab.controller.mounted.attachments", return_value={}))
        self.ready = self.enterContext(patch.object(session, "preflight"))
        self.launch = self.enterContext(
            patch.object(codex_server, "research", return_value=(self.events, 0))
        )

    def test_mounted_receipt_lookup_is_offline(self):
        self.enterContext(patch.object(session, "BASE", session.BASE.copy()))
        spec = dict(self.spec, role="worker", mcp={})
        with patch("arc_lab.controller.mcp.client.ready"):
            result = session.execute(spec, mounted_key="f" * 64)
        self.assertEqual(result["state"], "finished")
        self.assertTrue((self.work / ".git" / "HEAD").is_file())
        self.assertNotIn("remote", (self.work / ".git" / "config").read_text())
        self.assertEqual(result["value"]["changes"], {})
        query = dict(spec, journal=dict(manifest="f" * 64, receipt=result["receipt"]))
        self.assertEqual(session.journal_read(query)["recovered"], result)
        query["journal"]["manifest"] = "a" * 64
        with self.assertRaises(ValueError):
            session.journal_read(query)
        self.launch.assert_called_once()

    def test_quota_and_profile_replay(self):
        self.events[-1]["usage"].update(
            cached_input_tokens=12, reasoning_output_tokens=2
        )
        self.events.insert(2, dict(type="error", message="Reconnecting... 1/5"))
        self.events[1]["model"] = "reported"
        with patch(
            "arc_lab.controller.renew.sample_weekly",
            side_effect=[dict(used=3, reset=10), dict(used=5, reset=10)],
        ) as read:
            receipt = session.execute(self.spec, mounted_key="f"*64)
            self.assertEqual(receipt, session.execute(self.spec, mounted_key="f"*64))
            self.assertEqual(read.call_count, 2)
        self.assertEqual(receipt["input_tokens"] + receipt["output_tokens"], 34)
        self.assertEqual(
            (receipt["cached_input_tokens"], receipt["reasoning_output_tokens"]),
            (12, 2),
        )
        t = receipt["telemetry"]
        self.assertEqual(
            (t["requested_model"], t["reported_model"], t["effort"]),
            ("test", "reported", "low"),
        )
        self.assertEqual(
            (t["weekly_points"], t["error_events"], t["reconnects"]), (2, 1, 1)
        )

    def test_weekly_missing_reset_or_decrease(self):
        from arc_lab.controller.renew import weekly

        window = dict(windowDurationMins=10080, usedPercent=3, resetsAt=10)
        start = weekly(
            dict(
                primary=dict(window, windowDurationMins=300),
                secondary=window,
                credits="private",
            )
        )
        self.assertEqual(set(start), {"used", "reset", "sampled"})
        self.assertIsNone(weekly(dict(limitId="other", primary=window)))
        self.assertIsNone(weekly(dict(primary=dict(window, usedPercent=True))))
        for end in (None, dict(used=1, reset=10), dict(used=7, reset=11)):
            self.assertNotIn("weekly_points", session.telemetry([], start, end))
        self.assertEqual(session.telemetry([], start, start)["weekly_points"], 0)

    def test_quota_interruption_after_sealed_receipt(self):
        with patch(
            "arc_lab.controller.renew.sample_weekly",
            side_effect=[None, KeyboardInterrupt()],
        ):
            with self.assertRaises(KeyboardInterrupt):
                session.execute(self.spec, mounted_key="f"*64)
            replay = session.execute(self.spec, mounted_key="f"*64)
        self.launch.assert_called_once()
        self.assertEqual(replay["input_tokens"], 30)
        self.assertIsNone(replay["telemetry"]["weekly_after"])

    def test_quota_protocol(self):
        from arc_lab.controller import renew

        script = """
import sys,json
def read():return json.loads(sys.stdin.readline())
assert read()['method']=='initialize'
print(json.dumps(dict(id=1,result={})),flush=True)
assert read()==dict(method='initialized')
assert read()==dict(id=2,method='account/rateLimits/read',params={})
print(json.dumps(dict(id=2,result=dict(rateLimits=dict(
    limitId='codex',secondary=dict(windowDurationMins=10080,usedPercent=12,resetsAt=123)
)))),flush=True)
"""
        with patch.object(session, "BASE", [sys.executable, "-c", script]):
            self.assertEqual(renew.sample_weekly()["used"], 12)

    def test_repeat_after_restart(self):
        receipt = session.execute(self.spec, mounted_key="f"*64)
        self.assertEqual(receipt["state"], "finished")
        self.assertNotIn("private", json.dumps(receipt))
        self.assertEqual(session.execute(self.spec, mounted_key="f"*64), receipt)
        with self.assertRaises(ValueError):
            session.execute(dict(self.spec, packet={}), mounted_key="f"*64)
        self.launch.assert_called_once()

    def test_lost_delivery(self):
        self.launch.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            session.execute(self.spec, mounted_key="f"*64)
        for role in ["mastermind", "worker"]:
            with self.assertRaisesRegex(RuntimeError, "unresolved"):
                session.execute(dict(self.spec, role=role), mounted_key="f"*64)
        self.launch.assert_called_once()

    def test_missing_receipt(self):
        self.launch.return_value = self.events[:-1], 0
        self.assertEqual(session.execute(self.spec, mounted_key="f"*64)["state"], "unknown")
        with self.assertRaises(RuntimeError):
            session.execute(self.spec, mounted_key="f"*64)
        self.launch.assert_called_once()

    def test_no_login_or_unapproved_inputs(self):
        with self.assertRaises(ValueError):
            session.execute(dict(self.spec, api_key="unsupported"), mounted_key="f"*64)
        self.ready.side_effect = RuntimeError("login_required")
        denied = session.execute(self.spec, mounted_key="f"*64)
        self.assertEqual(denied["state"], "not_started")
        self.ready.side_effect = None
        self.assertEqual(session.execute(self.spec, mounted_key="f"*64), denied)
        self.launch.assert_not_called()

    def test_output_failure_keeps_accounting(self):
        self.events[2]["item"]["text"] = ""
        failed = session.execute(self.spec, mounted_key="f"*64)
        self.assertEqual(failed["state"], "failed")
        self.assertEqual(failed["input_tokens"], 30)
        self.assertNotIn("value", failed)

    def test_exclusive_writer(self):
        def nested(spec):
            with self.assertRaises(BlockingIOError):
                session.execute(dict(spec, role="worker"), mounted_key="f"*64)
            return self.events, 0

        self.launch.side_effect = nested
        self.assertEqual(session.execute(self.spec, mounted_key="f"*64)["state"], "finished")

    def test_prose_without_patch(self):
        self.events[2]["item"]["text"] = "No evidence of an improvement."
        self.spec["packet"]["snapshot"]["files"] = {"notes.md": "original\r\n"}
        result = session.execute(self.spec, mounted_key="f"*64)
        self.assertEqual(
            result["value"],
            dict(report="No evidence of an improvement.", changes={}),
        )

    def test_subprocess_multiple_changes_and_tools(self):
        self.spec.update(role="worker", timeout=600)
        files = {"lib/a.py": "v=1\n", "remove.me": "", "keep": "unchanged"}
        self.spec["packet"].update(
            snapshot=dict(files=files), context="earlier measurement", plan="compare"
        )
        cli = self.work.parent / "fixture.py"
        cli.write_text("""
import sys, json, subprocess
from pathlib import Path
""" + HANDSHAKE + """
assert "earlier measurement" in prompt and "v=1" not in prompt
assert Path("lib/a.py").read_text()=="v=1\\n"
Path("lib/a.py").write_text("v=2\\n")
Path("test.py").write_text("from lib.a import v\\nassert v==2\\n")
subprocess.run([sys.executable, "test.py"],check=True)
Path("remove.me").unlink()
Path(".arc-actions.json").write_text('[{"kind":"investigate"}]')
for i in range(8200):
    emit("item/agentMessage/delta",delta="progress")
for i in range(100):
    emit("item/completed",item=dict(type="commandExecution",exitCode=0,aggregatedOutput="x"*8000))
emit("item/completed",item=dict(type="agentMessage",text="Test passed. Needs replication."))
emit("thread/tokenUsage/updated",tokenUsage=dict(total=dict(inputTokens=31,outputTokens=7,cachedInputTokens=4,reasoningOutputTokens=1)))
emit("turn/completed",turn=dict(id="turn",status="completed"))
""")
        self.enterContext(patch("arc_lab.controller.renew.sample_weekly",return_value=None))
        self.enterContext(patch.object(codex_server, "_grant", return_value=dict(chatgptAccountId="acct",accessToken="fixture")))
        with patch.object(session, "BASE", [sys.executable, str(cli)]):
            self.launch.side_effect = REAL_INVOKE
            result = session.execute(self.spec, mounted_key="f"*64)
        self.assertEqual(result["input_tokens"], 31)
        self.assertEqual(result["output_tokens"], 7)
        self.assertEqual(result["state"], "finished")
        self.assertEqual(
            result["value"],
            dict(
                report="Test passed. Needs replication.",
                changes={
                    "lib/a.py": "v=2\n",
                    "test.py": "from lib.a import v\nassert v==2\n",
                    "remove.me": None,
                },
            ),
        )
        self.assertEqual(len(result["log"]), 64)
        self.assertEqual(len(result["log"][0]["output"]), 512)

    def test_unsafe_input(self):
        for name in (
            "../x",
            "/tmp/x",
            "x//y",
            ".git/config",
            ".codex/config.toml",
            ".arc-actions.json",
            "a/./b",
            ".arc/project.py",
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                session.stage({name: "x"})

    def test_unsafe_outputs_keep_receipts(self):
        output = self.work / "out"
        for create in (
            lambda: output.symlink_to(self.work.parent),
            lambda: os.mkfifo(output),
            lambda: output.write_bytes(b"\xff"),
            lambda: output.write_bytes(b"\0"),
        ):
            create()
            result = session.result(self.events, 0, {})
            self.assertEqual(result["state"], "failed")
            self.assertEqual(result["output_tokens"], 4)
            output.unlink()
        for text in ("{}", "[42]", '[{"x":NaN}]', '[{"x":"\\u0000"}]'):
            (self.work / session.ACTIONS).write_text(text)
            self.assertEqual(session.result(self.events, 0, {})["state"], "finished")

    def test_duplicate_usage_and_failure_log(self):
        events = self.events + [
            dict(type="turn.completed", usage=dict(input_tokens=0, output_tokens=15))
        ]
        self.assertEqual(session.result(events, 0, {})["state"], "unknown")
        self.events.insert(
            2,
            dict(
                type="item.completed",
                item=dict(
                    type="command_execution", exit_code=1, output="failed"
                ),
            ),
        )
        failed = session.result(self.events, 1, {})
        self.assertEqual(failed["state"], "failed")
        self.assertEqual(failed["log"][0]["output"], "failed")
        self.assertEqual(failed["input_tokens"], 30)

    def test_request_limits(self):
        with patch.object(session, "MAX_REQUEST", 1), self.assertRaises(ValueError):
            session.execute(self.spec, mounted_key="f"*64)
        with self.assertRaises(ValueError):
            session.execute(self.spec, mounted_key="")

    def test_tool_only_turn_keeps_failed_usage(self):
        self.events[2]["item"] = dict(
            type="command_execution", exit_code=1, aggregated_output="failure\x00"
        )
        self.events[2]["item"]["output"] = session.excerpt(self.events[2]["item"]["aggregated_output"], 512)
        result = session.result(self.events, 0, {})
        self.assertEqual(result["state"], "failed")
        self.assertNotIn("\x00", result["log"][0]["output"])
        self.assertEqual(result["output_tokens"], 4)
        self.assertEqual(session.result(self.events + [self.events[2]], 0, {})["state"], "unknown")

    def test_partial_workspace_is_only_failed_evidence(self):
        def fail(spec):
            (self.work / "trial.py").write_text("incomplete")
            (self.work / session.ACTIONS).write_text('[{"kind":"evaluation"}]')
            return self.events, 1

        self.launch.side_effect = fail
        result = session.execute(self.spec, mounted_key="f"*64)
        self.assertEqual(result["state"], "failed")
        self.assertEqual(result["value"]["changes"], {"trial.py": "incomplete"})
        self.assertNotIn("actions", result["value"])
        self.assertEqual(result["input_tokens"], 30)

    def test_both_slots_preserve_tool_usage_failure_and_interrupted_turns(self):
        self.enterContext(patch.object(session, "scratch_git"))
        self.enterContext(
            patch("arc_lab.controller.renew.sample_weekly", return_value=None)
        )
        tool = dict(
            type="item.completed",
            item=dict(type="command_execution", exit_code=0, output="result"),
        )
        complete = self.events[:2] + [tool] + self.events[2:]
        for slot in (1, 2):
            spec = dict(self.spec, role="worker")
            if slot == 2:
                spec["session_slot"] = 2
            for events, code, expected in (
                (complete, 0, "finished"),
                (complete, 1, "failed"),
                (complete[:-1], -15, "unknown"),
            ):
                with self.subTest(slot=slot, state=expected):
                    spec["operation"] = str(uuid.uuid4())
                    self.launch.reset_mock()
                    self.launch.return_value = (events, code)
                    result = session.execute(spec, mounted_key="f" * 64)
                    self.assertEqual(result["state"], expected)
                    self.assertEqual(result["log"], [tool["item"]])
                    if expected == "unknown":
                        with self.assertRaisesRegex(RuntimeError, "unresolved"):
                            session.execute(spec, mounted_key="f" * 64)
                    else:
                        self.assertEqual(
                            result["input_tokens"] + result["output_tokens"], 34
                        )
                        self.assertEqual(
                            session.execute(spec, mounted_key="f" * 64), result
                        )
                    self.launch.assert_called_once_with(spec)

    def test_independent_research_journals(self):
        from arc_lab.controller import codex_server, renew

        self.enterContext(patch.object(session, "BASE", session.BASE.copy()))
        self.enterContext(patch("arc_lab.controller.mcp.client.ready"))
        self.enterContext(patch.object(session, "scratch_git"))
        sample = self.enterContext(patch.object(renew, "sample_weekly"))
        second = dict(self.spec, role="worker", session_slot=2, mcp={})
        root = session.PROFILE.parent / "turns"
        root.mkdir()
        with session.turn_lock(root, False) as primary:
            primary.write_bytes(b"busy")
            def run(spec):
                with self.assertRaises(BlockingIOError):
                    session.execute(second, mounted_key="b"*64)
                self.assertTrue((root/"pending-2").exists())
                return self.events, 0
            with patch.object(codex_server, "research", side_effect=run) as invoke:
                first = session.execute(second, mounted_key="b"*64)
                self.assertEqual(first["state"], "finished")
                self.assertEqual(first, session.execute(second, mounted_key="b"*64))
                invoke.assert_called_once()
                sample.assert_not_called()
            self.assertEqual(primary.read_bytes(), b"busy")
            self.assertFalse((root/"pending-2").exists())
            primary.unlink()
        with session.auxiliary_lock(root), self.assertRaises(BlockingIOError):
            renew.run("e"*64)
        with self.assertRaises(ValueError):
            session.execute(second, mounted_key=None)
        with self.assertRaises(ValueError):
            session.execute(dict(second, session_slot=3), mounted_key="f"*64)

    def test_interrupted_app_server_preserves_redacted_failure(self):
        self.launch.side_effect = REAL_INVOKE
        self.enterContext(patch("arc_lab.controller.renew.sample_weekly",return_value=None))
        with patch.object(codex_server.Server,"start"), patch.object(codex_server.Server,"_rpc", return_value={"turn":{"id":"t"}}), patch.object(codex_server.Server,"_receive",side_effect=[
            dict(method="error",params=dict(threadId=None,turnId="t",error={"message":"429 private detail"})),
            ValueError("eof"),
        ]):
            result = session.execute(self.spec,mounted_key="f"*64)
        self.assertEqual(result["state"],"unknown")
        self.assertEqual(result["provider_status"],"rate_limited")
        self.assertTrue(result["started"])
        self.assertNotIn("private detail",str(result))

    def test_timeout_keeps_pending(self):
        self.enterContext(patch("arc_lab.controller.renew.sample_weekly",return_value=None))
        self.spec["timeout"] = 1
        with patch.object(
            session, "BASE", [sys.executable, "-c", "import time; time.sleep(60)"]
        ):
            self.launch.side_effect = REAL_INVOKE
            self.assertEqual(session.execute(self.spec, mounted_key="f"*64)["state"], "unknown")
        with self.assertRaisesRegex(RuntimeError, "unresolved"):
            session.execute(self.spec, mounted_key="f"*64)

    def test_redacted_provider_errors(self):
        for message, expected in (
            ("session expired", "expired_session"),
            ("401", "login_required"),
            ("quota exceeded", "rate_limited"),
            ("proxy timeout", "provider_unavailable"),
            ("unexpected", "unknown"),
        ):
            result = session.result(
                [dict(type="error", message=message + " private detail")], 1, {}
            )
            self.assertEqual(result["provider_status"], expected)
            self.assertEqual(result["state"], "unknown")
            self.assertNotIn("private detail", str(result))

    def test_preflight_policy(self):
        with (
            patch.object(session, "HELPERS", {}),
            patch.object(
                session.subscription, "inspect", return_value="session_detected"
            ),
            patch.object(session.subprocess, "run") as run,
        ):
            REAL_PREFLIGHT()
        args = run.call_args.args[0]
        self.assertIn(
            'permissions.arc.filesystem={"/profile"="deny","/work"="write","/tmp/arc"="write"}',
            args,
        )
        self.assertIn('default_permissions="arc"', args)
        self.assertIn("test ! -x /profile/turns", args[-1])
        self.assertIn("test ! -w /dev/termination-log", args[-1])
        self.assertIn("socket.AF_INET", args[-1])
        self.assertIn("socket.create_connection", args[-1])
        self.assertIn('interfaces != {"lo"}', args[-1])
        self.assertIn(session.environment_args(None)[-1], args)
        self.assertNotIn("OPENAI_API_KEY", run.call_args.kwargs["env"])

    def test_private_loopback_does_not_grant_proxy_access(self):
        import tomllib

        for values in (None, {}, {"SAMPLE": "private"}):
            args = session.environment_args(values)
            self.assertIn("features.network_proxy=true", args)
            policy = tomllib.loads(args[-1])["permissions"]["arc"]["network"]
            self.assertEqual(
                policy,
                dict(
                    enabled=True,
                    allow_local_binding=False,
                    allow_upstream_proxy=False,
                    domains={},
                ),
            )
            self.assertEqual(
                "shell_environment_policy.ignore_default_excludes=true" in args,
                bool(values),
            )
            self.assertNotIn("private", str(args))

        grant = {"HTTPS_PROXY": "http://private.invalid"}
        args = session.environment_args(grant, ["service.example"])
        policy = tomllib.loads(args[-1])["permissions"]["arc"]["network"]
        self.assertEqual(policy["domains"], {"service.example": "allow"})
        self.assertTrue(policy["allow_upstream_proxy"])
        self.assertFalse(policy["allow_local_binding"])
        self.assertNotIn("private", str(args))
        with self.assertRaises(ValueError):
            session.environment_args(grant, ["admin.lab"])
        with self.assertRaises(ValueError):
            session.environment_args({}, ["service.example"])
