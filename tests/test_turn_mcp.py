"""Credential-free rehearsal of the JSON-RPC bridge and turn boundaries."""

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from contextlib import nullcontext
from importlib.util import find_spec

from arc_lab.controller import mounted, session
from arc_lab.controller.mcp import registry, stdio, client


def request(name, **args):
    return dict(
        jsonrpc="2.0", id=1, method="tools/call", params=dict(name=name, arguments=args)
    )


class Bridge(unittest.TestCase):
    def test_research_in_one_session(self):
        for role in registry.RESEARCH:
            messages = [
                dict(
                    id=0, method="initialize", params=dict(protocolVersion="2025-06-18")
                ),
                dict(method="notifications/initialized"),
                dict(id=1, method="tools/list"),
                request("research.search", query="unordered"),
                request("research.get_related", node=42),
                request("research.get_evidence", node=43),
            ]
            stdin = io.BytesIO(
                b"".join(json.dumps(m).encode() + b"\n" for m in messages)
            )
            output = io.StringIO()
            call = Mock(
                side_effect=[
                    {"matches": [{"id": 42}]},
                    {"matches": [{"id": 43}]},
                    {"artifact": {"verdict": "passed"}},
                ]
            )
            stdio.serve(stdin, output, role, call)
            replies = [
                json.loads(line)["result"] for line in output.getvalue().splitlines()
            ]
            self.assertEqual(len(replies), 5)
            self.assertEqual(replies[1]["tools"], registry.advertised(role))
            self.assertEqual(call.call_count, 3)
            self.assertTrue(all("outputSchema" in tool for tool in replies[1]["tools"]))
            self.assertEqual(
                replies[4]["structuredContent"]["artifact"]["verdict"], "passed"
            )
            self.assertIn("passed", replies[4]["content"][0]["text"])

    def test_compact_bridge(self):
        for role in registry.RESEARCH:
            self.assertLess(
                len(json.dumps(registry.advertised(role))),
                len(json.dumps(registry.catalog(role))),
            )
        call = Mock(return_value={"agents": []})
        for name, error in (
            ("agents.list", False),
            ("goals.review", True),
            ("tools.invoke", True),
        ):
            msg = request("tools.invoke")
            msg["params"]["arguments"] = dict(name=name, arguments="{}")
            self.assertEqual(
                stdio.respond(msg, "worker", call)["result"]["isError"], error
            )
        call.assert_called_once_with(dict(name="agents.list", arguments={}))

    def test_review_options(self):
        args = dict(
            revision=1, outcome="retain", disposition="needs_direction",
            question="Which dataset?", reason="No new data", request_id="review",
        )
        for options in ("Choose a dataset", ["Dataset A", "Dataset B"]):
            registry.check("mastermind", "goals.review", dict(args, options=options))
        for options in ([], [False], [""], ["dataset"] * 9):
            with self.assertRaises(ValueError):
                registry.check("mastermind", "goals.review", dict(args, options=options))

    def test_discovery_and_direct_calls(self):
        worker = {t["name"]: t for t in registry.catalog("worker")}
        self.assertNotIn("goals.review", worker)
        self.assertNotIn(
            "artifact_ids", worker["investigations.create"]["inputSchema"]["properties"]
        )
        self.assertIn("goals.review", str(registry.launcher("mastermind")))
        self.assertNotIn("goals.review", str(registry.launcher("worker")))
        call = Mock()
        for msg in [
            request("goals.review", body="stop", request_id="a"),
            request(
                "investigations.create",
                title="x",
                body="y",
                priority=10,
                request_id="b",
            ),
            request("research.search", campaign="other", query="x"),
            request("research.search", query="x" * 501),
            request("research.get_node", node=True),
            request("research.record_finding", title="x", body="y"),
            request("artifacts.read", id=2, limit=4097),
        ]:
            self.assertTrue(stdio.respond(msg, "worker", call)["result"]["isError"])
        call.assert_not_called()

    def test_disconnection_is_not_an_empty_search(self):
        result = stdio.respond(
            request("research.search", query="x"),
            "worker",
            Mock(side_effect=OSError("private")),
        )["result"]
        self.assertTrue(result["isError"])
        self.assertNotIn("private", str(result))

    def test_private_binding_never_in_prompt_or_args(self):
        spec = dict(
            role="worker",
            packet=dict(snapshot=dict(files={})),
            mcp=dict(token="PRIVATE_MARKER"),
        )
        self.assertNotIn(b"PRIVATE_MARKER", session.prompt(spec))
        self.assertNotIn("PRIVATE_MARKER", str(registry.launcher("worker")))
        with patch.object(session, "BASE", session.BASE.copy()):
            session.configure_mounts("worker")
            self.assertIn('"/input/tree/request.json"="deny"', str(session.BASE))
            self.assertIn('"/artifacts-out"="write"', str(session.BASE))

    def test_handoff_limits(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "data.bin").write_bytes(b"\0\xff")
            self.assertEqual(
                mounted.decode_artifacts(dict(attachments=mounted.attachments(root))),
                {"data.bin": b"\0\xff"},
            )
            (root / "link").symlink_to(root / "data.bin")
            with self.assertRaises((ValueError, OSError)):
                mounted.attachments(root)
            (root / "link").unlink()
            (root / "large").write_bytes(b"x" * mounted.MAX_HANDOFF)
            with self.assertRaises(ValueError):
                mounted.attachments(root)

    def test_upload_retries_identical_data(self):
        with patch.object(
            client, "post", side_effect=[OSError(), {"stored": 1}]
        ) as send:
            self.assertEqual(client.upload({}, {"a": "YQ=="}), {"stored": 1})
            self.assertEqual(send.call_args_list[0], send.call_args_list[1])

    def test_required_contract(self):
        with patch.object(
            client,
            "post",
            return_value={"ready": True, "contract": registry.contract()},
        ):
            client.ready({})
            with patch.dict(registry.TOOLS, {"research.search": ((), False, {})}):
                with self.assertRaisesRegex(RuntimeError, "incompatible"):
                    client.ready({})

    def test_required_controller_before_launch(self):
        with (
            patch.object(client, "post", return_value={"error": "turn inactive"}),
            patch.object(client.time, "monotonic", side_effect=[0, 21]),
        ):
            with self.assertRaises(RuntimeError):
                client.ready({})


@unittest.skipUnless(find_spec("psycopg"), "controller dependency")
class Controller(unittest.TestCase):
    def test_missing_capability_and_role_rejection(self):
        from arc_lab.controller.mcp import api

        db = Mock()
        db.transaction.side_effect = nullcontext
        db.execute.return_value.fetchone.return_value = None
        body = dict(name="goals.review", arguments=dict(body="stop", request_id="stop"))
        self.assertEqual(api.call(db, "a" * 64, body), {"error": "turn inactive"})
        # This synthetic token belongs to a research worker. Do not let
        # the generic row mock fabricate a second, read-only chat grant.
        self.enterContext(patch.object(api, "chat_grant", return_value=None))
        db.execute.return_value.fetchone.return_value = dict(
            role="worker", attempt="fake", calls=0, bytes=0
        )
        self.assertIn("error", api.call(db, "a" * 64, body))
        db.execute.return_value.fetchone.return_value["calls"] = 128
        self.assertIn("budget", api.call(db, "a" * 64, body)["error"])

    def test_replay_and_revision_conflict(self):
        from arc_lab.controller.mcp import operations

        db = Mock()
        turn = dict(campaign="one", operation="op", role="mastermind", attempt="a")
        args = dict(request_id="u", id=1, expected_revision=1, priority=9)
        name = "investigations.reprioritise"
        db.execute.return_value.fetchone.side_effect = [
            None,
            {"revision": 2},
            {"id": 3},
        ]
        result = operations.invoke(db, turn, name, args)
        self.assertEqual(result["revision"], 2)
        fingerprint = db.execute.call_args.args[1][2]
        old = dict(fingerprint=fingerprint, outcome=result)
        db.execute.return_value.fetchone.side_effect = [old, old, None, None]
        self.assertEqual(operations.invoke(db, turn, name, args), result)
        self.assertIn(
            "error", operations.invoke(db, turn, name, dict(args, priority=8))
        )
        self.assertIn(
            "error", operations.invoke(db, turn, name, dict(args, request_id="new"))
        )

    def test_scoped_changes_and_evaluation_projections(self):
        from arc_lab.controller.mcp import operations

        turn = dict(campaign="one", role="worker", spec=dict(live=dict(paths=["src/"])))
        with (
            patch.object(
                operations.graph,
                "lookup",
                return_value=dict(id=1, kind="implementation", author="worker"),
            ),
            patch.object(
                operations.graph,
                "artifact",
                return_value=dict(changes={"src/a": "ok", "hidden": "private"}),
            ),
        ):
            self.assertEqual(
                operations.invoke(
                    None, turn, "research.get_implementation", dict(node=1)
                )["paths"],
                ["src/a"],
            )
            with self.assertRaises(ValueError):
                operations.invoke(
                    None,
                    turn,
                    "research.get_implementation",
                    dict(node=1, path="hidden"),
                )
        rows = [
            dict(
                id=i,
                kind="evaluation",
                author="evaluator",
                status="passed",
                body="private",
                metadata=dict(base=i),
            )
            for i in (1, 2)
        ]
        with patch.object(operations.graph, "lookup", side_effect=rows):
            value = operations.invoke(
                None, turn, "research.compare_results", dict(left=1, right=2)
            )
            self.assertIn("base", value["mismatched"])
            self.assertNotIn("private", str(value))

    def test_quota_and_filenames(self):
        from arc_lab.controller.mcp import artifacts

        db = Mock()
        db.execute.return_value.fetchall.return_value = []
        db.execute.return_value.fetchone.return_value = {"n": artifacts.QUOTA}
        turn = dict(campaign="one", role="worker", attempt="a", investigation=1)
        self.assertIn("error", artifacts.upload(db, turn, {"x": "YQ=="}))
        with self.assertRaises(ValueError):
            artifacts.upload(db, turn, {"../x": "YQ=="})
        with patch.object(artifacts, "content", return_value=("x", b"sample")):
            with self.assertRaises(ValueError):
                artifacts.attach(db, "one", [1], {"x": b"other"})

    def test_private_tls_transport(self):
        """Exercise the actual HTTPS client and handler without binding a TCP port."""
        import socket
        import ssl
        import subprocess
        import threading
        from arc_lab.controller.mcp import api

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cert = root / "tls.crt"
            key = root / "tls.key"
            config = root / "fixture.cnf"
            config.write_text(
                "[req]\ndistinguished_name=dn\nprompt=no\nx509_extensions=server\n[dn]\nCN=turn.invalid\n[server]\nsubjectAltName=DNS:turn.invalid\nbasicConstraints=CA:TRUE\n"
            )
            subprocess.run(
                [
                    "openssl",
                    "req",
                    "-new",
                    "-x509",
                    "-newkey",
                    "rsa:2048",
                    "-nodes",
                    "-sha256",
                    "-days",
                    "1",
                    "-config",
                    str(config),
                    "-keyout",
                    str(key),
                    "-out",
                    str(cert),
                ],
                check=True,
                capture_output=True,
            )
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.load_cert_chain(cert, key)
            local, remote = socket.socketpair()
            local.settimeout(5)
            remote.settimeout(5)

            def process():
                with tls.wrap_socket(remote, server_side=True) as channel:
                    api.Handler(channel, ("fixture", 0), None)

            token = "b" * 64
            with (
                patch.object(api, "connect", return_value=nullcontext("fixture")),
                patch.object(api, "call", return_value=dict(ready=True)) as service,
                patch.object(
                    client.http.client.HTTPConnection,
                    "connect",
                    lambda conn: setattr(conn, "sock", local),
                ),
            ):
                thread = threading.Thread(target=process)
                thread.start()
                result = client.post(
                    dict(token=token, host="turn.invalid", ca=cert.read_text()),
                    dict(ready=True),
                )
                thread.join(5)
                self.assertFalse(thread.is_alive())
                service.assert_called_once_with("fixture", token, dict(ready=True))
                self.assertEqual(result, dict(ready=True))
