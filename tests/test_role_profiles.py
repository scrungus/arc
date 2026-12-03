import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

from arc_lab.role_profiles import profiles, selection
from campaigns.jev import commission
from campaigns.jev.worker_task import evaluate


class Responses(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.routes.append(
            (request["model"], request.get("reasoning", {}).get("effort"))
        )
        answer = (
            {"expression": "(-score, doc_id)"}
            if "Author a Python tuple" in json.dumps(request["input"])
            else {
                "choice": "stop",
                "rationale": "fixture",
                "alternatives": "review",
                "prediction": "fixture",
            }
        )
        item = dict(
            id="msg",
            type="message",
            role="assistant",
            content=[dict(type="output_text", text=json.dumps(answer))],
        )
        usage = dict(
            input_tokens=37,
            output_tokens=11,
            total_tokens=48,
            input_tokens_details={"cached_tokens": 9},
            output_tokens_details={"reasoning_tokens": 4},
        )
        events = [
            dict(type="response.created", response={"id": "resp"}),
            dict(type="response.output_item.done", output_index=0, item=item),
            dict(
                type="response.completed",
                response=dict(
                    id="resp", status="completed", output=[item], usage=usage
                ),
            ),
        ]
        body = "".join(f"data: {json.dumps(e)}\n\n" for e in events).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class RoleProfiles(unittest.TestCase):
    def test_validation_and_artifact_boundary(self):
        self.assertEqual(profiles(None)["worker"], selection("worker"))
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "roles.json"
            for bad in [
                {"planner": {}},
                {"worker": {"effort": "low"}},
                {"mastermind": {"model": "--config", "effort": "low"}},
            ]:
                f.write_text(json.dumps(bad))
                with self.assertRaises(ValueError):
                    profiles(f)
        for expr in ["__import__('os')", "(score,doc_id)", "(-score, -doc_id)"]:
            with self.assertRaises(ValueError):
                evaluate({"expression": expr})

    @unittest.skipUnless(shutil.which("codex"), "Codex CLI not installed")
    def test_commission_and_worker_share_budget(self):
        # The process is the actual CLI. Substitute only the container launcher and
        # the provider endpoint; no operator config, profile or credential is used.
        native = subprocess.run
        with (
            tempfile.TemporaryDirectory() as tmp,
            HTTPServer(("127.0.0.1", 0), Responses) as server,
        ):
            base = Path(tmp)
            home = base / "home"
            home.mkdir()
            config = base / "roles.json"
            env = {
                "PATH": os.environ["PATH"],
                "HOME": str(home),
                "CODEX_HOME": str(home),
                "LANG": "C.UTF-8",
            }
            catalog = json.loads(
                native(
                    ["codex", "debug", "models", "--bundled"],
                    env=env,
                    capture_output=True,
                    check=True,
                ).stdout
            )["models"]
            choices = [
                r["slug"]
                for r in catalog
                if {"high", "low"}
                <= {e["effort"] for e in r["supported_reasoning_levels"]}
            ]
            strong, light = choices[:2]
            config.write_text(
                json.dumps(
                    {
                        "mastermind": {"model": strong, "effort": "high"},
                        "worker": {"model": light, "effort": "low"},
                    }
                )
            )
            server.routes = []
            threading.Thread(target=server.serve_forever, daemon=True).start()

            def fixture(args, **kwargs):
                if args[0] != commission.ROOT / "runner/preflight":
                    return native(args, **kwargs)
                self.assertEqual(args[1], "plan")
                return native(
                    [
                        "codex",
                        "-c",
                        'model_provider="fixture"',
                        "-c",
                        'model_providers.fixture.name="fixture"',
                        "-c",
                        f'model_providers.fixture.base_url="http://127.0.0.1:{server.server_port}/v1"',
                        "-c",
                        'model_providers.fixture.wire_api="responses"',
                        "exec",
                        *args[2:],
                        "--json",
                        "--ephemeral",
                        "--skip-git-repo-check",
                        "-",
                    ],
                    env=env,
                    cwd=home,
                    **kwargs,
                )

            def invoke(name, *flags):
                out = io.StringIO()
                with (
                    patch.object(
                        sys, "argv", ["commission", str(base), str(base / name), *flags]
                    ),
                    patch.object(commission, "brief", return_value="offline fixture"),
                    patch.object(subprocess, "run", side_effect=fixture),
                    contextlib.redirect_stdout(out),
                ):
                    commission.main()
                return json.loads(out.getvalue())

            try:
                invoke("default", "--token-limit", "144")
                invoke("planner", "--role-config", str(config))
                worker = invoke(
                    "worker", "--role-config", str(config), "--worker-task", "rank-key"
                )
                self.assertEqual(worker["artifact"]["expression"], "(-score, doc_id)")
                self.assertEqual(server.routes[1:], [(strong, "high"), (light, "low")])
                rejected = invoke("denied", "--worker-task", "rank-key")
                self.assertEqual(rejected["state"], "budget exhausted")
                self.assertEqual(len(server.routes), 3)
                with sqlite3.connect(base / "codex-campaign.sqlite3") as db:
                    rows = db.execute(
                        "select role,requested_model,requested_effort,input_total+output_total from codex_roles join codex_attempts using(operation) order by codex_roles.rowid"
                    ).fetchall()
                self.assertEqual(
                    rows,
                    [
                        ("mastermind", None, None, 48),
                        ("mastermind", strong, "high", 48),
                        ("worker", light, "low", 48),
                    ],
                )
            finally:
                server.shutdown()
