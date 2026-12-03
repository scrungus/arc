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
        if getattr(self.server, "delegate", False) and "expression" not in answer:
            body = json.dumps(request["input"])
            if "artifact_sha256" in body:
                self.server.saw_verdict = (
                    "passed" in body and "(-score, doc_id)" not in body
                )
            elif "worker:rank-key" in body:
                answer["choice"] = "worker:rank-key"
        if getattr(self.server, "shortlist", False):
            body = json.dumps(request["input"])
            if "Implement a budgeted lexical shortlist" in body:
                from campaigns.jev.shortlist_patch import BASE
                answer = dict(path="shortlist.sql", base_sha256=BASE,
                              replacement="SELECT doc_id FROM candidates ORDER BY lexical_score DESC, doc_id ASC LIMIT :budget;")
            elif "patch_sha256" in body:
                self.server.saw_patch = "passed" in body and "SELECT doc_id" not in body
            elif "worker:shortlist-patch" in body:
                answer["choice"] = "worker:shortlist-patch"
        if getattr(self.server, "product", False):
            body = json.dumps(request["input"])
            if "Add a Rust argument-count guard" in body:
                from campaigns.jev import product_worker
                answer = dict(path=product_worker.PATH, base_sha256=product_worker.sha(product_worker.sources()[product_worker.PATH]),
                              guard='if std::env::args().count() != 2 { return Err("usage: jev-engine DATABASE".into()); }')
            elif "patch_sha256" in body:
                self.server.product_passed = "passed" in body and "return Err" not in body
            elif "worker:jev-cli-arity" in body:
                answer.update(choice="worker:jev-cli-arity", prediction="Reject surplus arguments before opening the DB and preserve stats.")
        stage = getattr(self.server, "mixed_stage", None)
        if stage:
            body = json.dumps(request["input"])
            if stage == "mixed":
                turn = self.server.mixed_turn
                self.server.mixed_turn += 1
                if turn == 0:
                    assert "composition" in body and "worker:job-field-text" in body
                    answer["choice"] = "composition"
                elif turn == 1:
                    assert "pair_calls" in body
                    answer["choice"] = "worker:job-field-text"
                elif turn == 2:
                    from campaigns.jev import product_worker
                    path = "src/lib.rs"
                    answer = dict(path=path, base_sha256=product_worker.sha(product_worker.sources()[path]),
                                  replacement='filter(|s| !s.is_empty() && (k != "text" || !s.trim().is_empty()))')
                else:
                    assert "patch_sha256" in body and "catalog_sha256" in body
                    answer["choice"] = "stop"
            elif stage == "checkpoint":
                if "Author a Python tuple" in body:
                    answer = {"expression": "(-score, doc_id)"}
                elif self.server.checkpoint_turn == 0:
                    answer["choice"] = "worker:rank-key"
                    self.server.checkpoint_turn += 1
                else:
                    answer["choice"] = "stop"
            else:
                assert self.server.ancestor_pin in body and "research_context" in body
                answer["choice"] = "stop"
        if hasattr(self.server, "answer"):
            answer = self.server.answer(request)
        item = dict(
            id="msg",
            type="message",
            role="assistant",
            content=[dict(type="output_text", text=getattr(self.server,"raw_output",None) or json.dumps(answer))],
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
                    patch.object(commission.launcher, "preflight"),
                    patch.object(commission.launcher, "execute", side_effect=lambda args, data, record: fixture(args, input=data, capture_output=True, timeout=350)),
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
                with contextlib.closing(sqlite3.connect(base / "codex-campaign.sqlite3")) as db:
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
                # New fixture campaign: one selection, one worker, then a review of its verdict.
                base = base / "automatic"
                base.mkdir()
                server.delegate = True
                flags = [
                    "--role-config",
                    str(config),
                    "--enable-worker-task",
                    "rank-key",
                ]
                report = invoke("tranche", "--token-limit", "144", *flags)
                self.assertTrue(server.saw_verdict)
                self.assertEqual(report["state"], "stopped")
                self.assertEqual(report["results"][0]["choice"], "worker:rank-key")
                self.assertEqual(
                    server.routes[-3:],
                    [(strong, "high"), (light, "low"), (strong, "high")],
                )
                self.assertEqual(report["codex_usage"]["known_tokens"], 144)
                before = len(server.routes)
                self.assertEqual(invoke("tranche", *flags), report)
                self.assertEqual(len(server.routes), before)
                # Same mixed compact entry, offline pinned Codex mastermind and an
                # independently metered fixture worker. Only planner calls hit the local server.
                prior_base = base
                base = base / "split-adapters"
                base.mkdir()
                before_split = len(server.routes)
                split = invoke("trial", "--compact-handoff", "--worker-backend", "fixture",
                               "--enable-worker-task", "rank-key", "--token-limit", "100")
                self.assertEqual(split["results"][0]["choice"], "worker:rank-key")
                self.assertEqual(split["codex_usage"]["known_tokens"], 100)
                self.assertEqual(len(server.routes) - before_split, 2)
                base = prior_base
                before = len(server.routes)
                base = base / "last-turn"
                base.mkdir()
                report = invoke("tranche", "--token-limit", "48", *flags)
                self.assertEqual(report["state"], "token limit reached")
                self.assertEqual(report["experiments"], 0)
                self.assertEqual(len(server.routes), before + 1)
                base = base / "patch"
                base.mkdir()
                server.shortlist = True
                flags[-1] = "shortlist-patch"
                flags.append("--worker-only")
                report = invoke("trial", "--token-limit", "144", *flags)
                self.assertTrue(server.saw_patch)
                artifact = base / "trial/delegated-shortlist-patch/candidate.patch"
                self.assertIn("+SELECT doc_id", artifact.read_text())
                self.assertEqual(report["codex_usage"]["known_tokens"], 144)
                self.assertEqual(server.routes[-3:], [(strong,"high"), (light,"low"), (strong,"high")])
                before = len(server.routes)
                self.assertEqual(invoke("trial", *flags), report)
                self.assertEqual(len(server.routes), before)
                if os.environ.get("ARC_RUN_PRODUCT_FIXTURE") == "1":
                    base = base / "product"
                    base.mkdir()
                    server.shortlist = False
                    server.product = True
                    flags[flags.index("shortlist-patch")] = "jev-cli-arity"
                    report = invoke("trial", "--token-limit", "144", *flags)
                    self.assertTrue(server.product_passed)
                    work = base / "trial/delegated-jev-cli-arity"
                    evidence = json.loads((work / "worker.jsonl").read_text().splitlines()[-1])["artifact"]
                    self.assertEqual(evidence["baseline"], "surplus_accepted")
                    self.assertEqual(evidence["candidate"], "surplus_rejected_before_open")
                    self.assertEqual(evidence["patch_sha256"], commission.digest((work / "candidate.patch").read_bytes()))
                    with contextlib.closing(sqlite3.connect(base / "codex-campaign.sqlite3")) as ledger:
                        self.assertEqual(ledger.execute("select count(*) from codex_attempts").fetchone()[0], 3)
                    self.assertEqual(report["codex_usage"]["known_tokens"], 144)
                    self.assertEqual(server.routes[-3:], [(strong, "high"), (light, "low"), (strong, "high")])
                    count = len(server.routes)
                    self.assertEqual(invoke("trial", *flags), report)
                    self.assertEqual(len(server.routes), count)
                    # Add a previously unregistered task using data alone.
                    from campaigns.jev import task_catalog
                    base = base / "mixed"
                    base.mkdir()
                    catalog = json.loads(Path(task_catalog.__file__).with_name("worker-catalog.json").read_bytes())
                    task = catalog["tasks"][0].copy()
                    task.update(id="job-field-text", field="text", objective="Reject whitespace-only text values on upsert while preserving nonblank inputs.")
                    catalog["tasks"].append(task)
                    manifest = base / "catalog.json"
                    manifest.write_text(json.dumps(catalog))
                    flags = ["--worker-catalog", str(manifest), "--worker-catalog-sha256",
                             commission.digest(manifest.read_bytes()), "--role-config", str(config),
                             "--emergency-max-calls", "3"]
                    server.delegate = server.product = False
                    server.mixed_stage = "mixed"
                    server.mixed_turn = 0
                    report = invoke("research", "--token-limit", "500", *flags)
                    self.assertEqual([r["choice"] for r in report["results"]], ["composition", "worker:job-field-text"])
                    self.assertEqual(report["results"][0]["summary"], commission.dispatch("composition", base)[1])
                    self.assertEqual(report["results"][1]["summary"]["verdict"], "passed")
                    self.assertEqual(report["codex_usage"]["known_tokens"], 192)
                    server.ancestor_pin = commission.digest(commission.encode(report))
                    server.mixed_stage = "checkpoint"
                    server.checkpoint_turn = 0
                    checkpoint = invoke("checkpoint", "--worker-only", "--enable-worker-task", "rank-key",
                                        "--continuation", str(base / "research/loop.db"), "--emergency-max-calls", "2")
                    self.assertEqual(checkpoint["results"][0]["choice"], "worker:rank-key")
                    server.mixed_stage = "continued"
                    final = invoke("continue", "--continuation", str(base / "checkpoint/loop.db"), *flags)
                    self.assertEqual(final["research_context"][-1]["report_sha256"], server.ancestor_pin)
                    self.assertEqual(final["codex_usage"]["known_tokens"], 384)
            finally:
                server.shutdown()
