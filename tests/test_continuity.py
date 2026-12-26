"""No credentials or real inference. Test the protected store and accounting boundary."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

from arc_lab.controller import continuity, session
from arc_lab.controller.codex_server import Server, _charge


def total(n):
    return dict(
        inputTokens=n,
        cachedInputTokens=n // 2,
        outputTokens=n // 10,
        reasoningOutputTokens=n // 20,
    )


class History(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(session, "PROFILE", self.root / "private"))
        (self.root / "turns").mkdir()
        self.home = self.root / "home"
        path = self.home / "sessions" / "rollout-id.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text(
            json.dumps(dict(payload=dict(type="task_complete", turn_id="B"))) + "\n"
        )
        (self.home / "auth.json").write_text("not for export")
        self.cp = self.history().checkpoint(
            Mock(
                thread="id",
                previous=total(200),
                model="model",
                steps=[dict(actions=[], usage=dict(input_tokens=100))],
            ),
            dict(state="finished", turn="B"),
        )

    def history(self, account="account", scope="campaign", role="worker", args=None):
        parent = dict(scope=scope)
        if hasattr(self, "cp"):
            parent.update(parent="op", ticket=self.cp)
        return continuity.History(
            dict(operation="op", role=role, packet=dict(history=parent)),
            account,
            self.root / "new" if hasattr(self, "cp") else self.home,
            args or [],
        )

    def test_identity_and_single_consumer(self):
        for changes in [
            dict(account="other"),
            dict(scope="other"),
            dict(role="mastermind"),
            dict(args=["changed"]),
        ]:
            self.assertIsNone(self.history(**changes).restore())
        client = self.history()
        cp, path = client.restore()
        self.assertEqual(cp["total"], total(200))
        self.assertTrue(path.exists())
        self.assertFalse((self.root / "new" / "auth.json").exists())
        self.assertIsNone(self.history().restore())
        with self.assertRaises(ValueError):
            client.journal(Mock(previous=total(201)))
        client.journal(Mock(previous=total(200), thread="id"))
        self.assertEqual(
            json.loads(next((self.root / "turns").glob("*.baseline")).read_text())[
                "previous"
            ],
            total(200),
        )

    def test_revoke(self):
        continuity.purge(self.root / "turns", revoke=True)
        self.assertIsNone(self.history().restore())

    def test_expired(self):
        with patch.object(continuity.time, "time", return_value=10**11):
            self.assertIsNone(self.history().restore())

    def test_siblings_and_reset(self):
        for _ in range(3):
            self.assertEqual(_charge(total(200), total(300))["input_tokens"], 100)
        for bad in [
            total(200),
            total(100),
            dict(total(300), cachedInputTokens=250),
            dict(total(300), reasoningOutputTokens=25),
        ]:
            with self.assertRaises(ValueError):
                _charge(total(200), bad)

    def test_duplicate_updates_and_conflict(self):
        for sequence in ([200, 300, 300], [200, 300, 290], []):
            client = Server()
            client.previous = total(200)
            client.thread = "a"
            client.deadline = 10**12
            client._rpc = Mock(return_value=dict(turn=dict(id="t")))
            client._receive = Mock(
                side_effect=[
                    *[
                        dict(
                            method="thread/tokenUsage/updated",
                            params=dict(
                                threadId="a",
                                turnId="t",
                                tokenUsage=dict(total=total(k)),
                            ),
                        )
                        for k in sequence
                    ],
                    dict(
                        method="turn/completed",
                        params=dict(threadId="a", turn=dict(id="t", status="failed")),
                    ),
                ]
            )
            if sequence and sequence[-1] == 300:
                reply = client._reply("x")
                self.assertEqual(reply["state"], "failed")
                self.assertEqual(reply["usage"]["input_tokens"], 100)
                self.assertEqual(len(client.steps), 1)
            else:
                with self.assertRaises(ValueError):
                    client._reply("x")

    def test_delta_preserves_changed_evidence(self):
        node = dict(id=1, body="unchanged")
        other = dict(id=2, body="new contradiction")
        context = dict(nodes=[node, other])
        spec = dict(
            role="worker",
            packet=dict(
                context=context,
                snapshot=dict(files={}, base="new"),
                objective="updated goal",
                paths=["path"],
                history=dict(ticket="private"),
            ),
        )
        cp = dict(seen={"1": continuity.fingerprint(node), "2": "outdated"}, base="old")
        prompt = session.prompt(spec, parent=cp)
        self.assertNotIn(b"private", prompt)
        self.assertIn(b'"unchanged_ids":[1]', prompt)
        self.assertIn(b"new contradiction", prompt)
        self.assertNotIn(b"preview", prompt)
        self.assertEqual(context["nodes"], [node, other])
        self.assertIn(b'"body":"unchanged"', session.prompt(spec))

    def test_long_history_or_compaction_forces_fresh_handoff(self):
        history = self.history()
        history.spec["packet"]["turn_reserve"] = 99
        self.assertIsNone(history.restore())
        self.assertIsNone(
            history.checkpoint(
                Mock(steps=[dict(actions=["contextCompaction"])]),
                dict(state="finished"),
            )
        )

    def test_changed_history_is_never_loaded(self):
        for file in (self.root / "turns").glob("history-*.json"):
            file.write_text("corrupt")
        self.assertIsNone(self.history().restore())
