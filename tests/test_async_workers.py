import contextlib
import hashlib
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
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from test_role_profiles import Responses
from arc_lab import token_usage, limit_policy
from arc_lab.role_profiles import selection
from campaigns.jev import async_workers as scheduler, commission


class AsyncAdmission(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        scheduler.initialize(self.db)
        limit_policy.configure(self.db, "soft", 100)

    def reserve(self, name, exposure, role="worker"):
        return scheduler.reserve(
            self.db, "run", name, selection(role), exposure, 100, {}, 2
        )

    def test_pressure_overrun_and_unknown(self):
        a = self.reserve("one", 60)
        self.assertIsNone(self.reserve("two", 41))
        b = self.reserve("two", 40)
        self.assertIsNone(self.reserve("three", 1))
        token_usage.observe(self.db, a, "a", dict(input_tokens=101, output_tokens=2))
        self.assertIsNone(self.reserve("planner", 1, "mastermind"))
        self.db.execute("update async_ops set phase='unknown' where id=?", (b,))
        self.db.commit()
        with self.assertRaisesRegex(RuntimeError, "unresolved"):
            self.reserve("planner", 1, "mastermind")
        self.assertEqual(
            token_usage.summary(self.db), dict(known_tokens=103, unknown_attempts=1)
        )

    def test_role_reservations_job_limits_and_breakdown(self):
        db = self.db
        db.executemany(
            "INSERT INTO campaign_role_limits VALUES(?,?)",
            [("mastermind", 15), ("worker", 75)],
        )
        db.commit()
        args = (
            "run",
            "task",
            selection("worker", "fixture-model", "low"),
            40,
            100,
            {},
            2,
        )
        self.assertIsNone(scheduler.reserve(db, *args, job_limit=39))
        first = scheduler.reserve(db, *args, job_limit=40)
        self.assertIsNone(self.reserve("second", 36))
        self.assertIsNone(self.reserve("planner", 16, "mastermind"))
        master = self.reserve("planner", 15, "mastermind")
        self.assertIsNotNone(master)
        token_usage.observe(
            db,
            first,
            "w",
            dict(input_tokens=30, output_tokens=10, cached_input_tokens=20),
        )
        token_usage.observe(
            db,
            first,
            "w",
            dict(input_tokens=30, output_tokens=10, cached_input_tokens=20),
        )
        totals = next(x for x in token_usage.role_totals(db) if x["role"] == "worker")
        self.assertEqual(
            (
                totals["requested_model"],
                totals["resolved_model"],
                totals["input_tokens"],
                totals["output_tokens"],
                totals["cached_input_observed"],
            ),
            ("fixture-model", None, 30, 10, 20),
        )
        self.assertIsNone(self.reserve("second", 36))
        self.assertIsNotNone(self.reserve("second", 35))

    def test_exclusive_is_opt_in_and_invalid_mode_never_falls_back(self):
        for task, mode, expected in [("a", "shared", "shared"), ("b", "exclusive", "worker-1")]:
            op = scheduler.reserve(self.db, "run", task, selection("worker"), 10, 100,
                                   {}, 2, login_profile=mode)
            slot, = self.db.execute("SELECT slot FROM async_profile_slots WHERE id=?", (op,)).fetchone()
            self.assertEqual(slot, expected)
        with self.assertRaisesRegex(ValueError, "login profile"):
            scheduler.reserve(self.db, "run", "invalid", selection("worker"), 10, 100,
                              {}, 2, login_profile="typo")

    def test_stale_message_without_receipt_is_unknown_and_never_replayed(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            path, state = base / "db", base / "tranche"
            state.mkdir()
            cfg = dict(workers=2, mastermind_exposure=10, worker_exposure=10,
                       planner_calls=2, dependencies={"a": []})
            roles = {r: selection(r) for r in ("worker", "mastermind")}
            with contextlib.closing(sqlite3.connect(path)) as db:
                token_usage.campaign_scope(db, 100)
                with patch.object(commission, "plan", side_effect=RuntimeError("refresh_token_reused")) as invoke:
                    for _ in range(2):
                        report = scheduler.run(db, path, state, {}, {"a":{"objective":"test"}},
                                               cfg, roles, 100, invoke)
                        self.assertEqual(report["codex_usage"], {"known_tokens":0, "unknown_attempts":1})
                    invoke.assert_called_once()

    def test_failed_worker_and_unknown_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            path = base / "db"
            state = base / "tranche"
            state.mkdir()
            with contextlib.closing(sqlite3.connect(path)) as db:
                scheduler.initialize(db)
                token_usage.campaign_scope(db, 300)
                cfg = dict(
                    workers=2,
                    mastermind_exposure=20,
                    worker_exposure=20,
                    planner_calls=2,
                    dependencies={"a": [], "b": ["a"]},
                )
                roles = {r: selection(r) for r in ("worker", "mastermind")}
                counter = []

                def invoke(packet, account, profile):
                    counter.append(profile["role"])
                    rc = dict(
                        thread=str(len(counter)),
                        usage=dict(input_tokens=10, output_tokens=1),
                    )
                    account(rc)
                    if profile["role"] == "worker":
                        raise ValueError("malformed fixture")
                    return dict(
                        choice="a" if len(counter) == 1 else "stop", prediction="test"
                    ), rc

                with patch.object(scheduler.task_catalog, "packet", return_value={}):
                    result = scheduler.run(
                        db,
                        path,
                        state,
                        {},
                        {"a": {"objective": "test"}, "b": {"objective": "test"}},
                        cfg,
                        roles,
                        300,
                        invoke,
                    )
                self.assertEqual(counter, ["mastermind", "worker", "mastermind"])
                self.assertEqual(result["events"][0]["state"], "failed")
                self.assertNotIn("b", result["jobs"])
                self.assertEqual(result["codex_usage"]["known_tokens"], 33)

    def test_contending_connections_and_resolved_model(self):
        from concurrent.futures import ThreadPoolExecutor

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "db"
            with contextlib.closing(sqlite3.connect(path)) as db:
                scheduler.initialize(db)
                db.execute("insert into campaign_role_limits values('worker',70)")
                db.commit()
                gate = threading.Barrier(2)

                def submit(name):
                    with contextlib.closing(sqlite3.connect(path)) as writer:
                        gate.wait(5)
                        return scheduler.reserve(
                            writer,
                            "run",
                            name,
                            selection("worker", "fixture", "low"),
                            40,
                            100,
                            {},
                            2,
                        )

                with ThreadPoolExecutor(max_workers=2) as pool:
                    admitted = [op for op in pool.map(submit, ("a", "b")) if op]
                self.assertEqual(len(admitted), 1)
                (op,) = admitted

                def invoke(packet, account, role):
                    receipt = dict(
                        thread="fixture",
                        usage=dict(
                            input_tokens=25, output_tokens=2, cached_input_tokens=9
                        ),
                        resolved_model="fixture-pinned-revision",
                    )
                    return {}, receipt

                scheduler.perform(path, op, {}, selection("worker"), invoke)
                self.assertEqual(
                    token_usage.role_totals(db)[0]["resolved_model"],
                    "fixture-pinned-revision",
                )
                # With global budget 50, the remaining role budget is ample but total headroom is not.
                self.assertIsNone(
                    scheduler.reserve(
                        db, "run", "c", selection("worker"), 24, 50, {}, 2
                    )
                )

    def test_restart_settled_answer_finishes_without_resubmission(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            state = base / "tranche"
            state.mkdir()
            path = base / "db"
            roles = {r: selection(r) for r in ("worker", "mastermind")}
            cfg = dict(
                workers=1,
                mastermind_exposure=10,
                worker_exposure=10,
                planner_calls=1,
                dependencies={"a": []},
            )
            catalog = {"a": {"objective": "synthetic"}}
            key = str(state.resolve())
            contract = commission.digest(
                commission.encode([{}, catalog, cfg, roles, 100])
            )
            with contextlib.closing(sqlite3.connect(path)) as db:
                scheduler.initialize(db)
                token_usage.campaign_scope(db, 100)
                db.execute("insert into async_runs values(?,?,NULL)", (key, contract))
                db.commit()
                master = scheduler.reserve(
                    db, key, "turn-1", roles["mastermind"], 10, 100, {}, 1
                )
                worker = scheduler.reserve(
                    db, key, "a", roles["worker"], 10, 100, {"decision_id": master}, 1
                )
                for op in (master, worker):
                    token_usage.observe(
                        db, op, op, dict(input_tokens=5, output_tokens=2)
                    )
                db.execute(
                    "update async_ops set phase='consumed',packet=? where id=?",
                    (json.dumps({"events": []}), master),
                )
                db.execute(
                    "update async_ops set phase='answered',result=? where id=?",
                    (json.dumps({"answer": {"fixture": 1}}), worker),
                )
                db.commit()

            def no_provider(*args):
                raise AssertionError("resubmission")

            evidence = dict(
                verdict="passed",
                patch_sha256="a" * 64,
                evaluator_sha256="b" * 64,
                revision="fixture",
                cases=1,
            )
            with (
                contextlib.closing(sqlite3.connect(path)) as db,
                patch.object(
                    scheduler.task_catalog, "evaluate", return_value=evidence
                ) as grade,
            ):
                for _ in range(2):
                    report = scheduler.run(
                        db, path, state, {}, catalog, cfg, roles, 100, no_provider
                    )
                    self.assertEqual(report["events"][0]["job_id"], worker)
                    self.assertEqual(report["codex_usage"]["known_tokens"], 14)
                grade.assert_called_once()

    def test_restart_delivers_queued_verdict_in_one_compact_turn(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "tranche"
            state.mkdir()
            path = Path(tmp) / "campaign.db"
            key = str(state.resolve())
            roles = {r: selection(r) for r in ("worker", "mastermind")}
            cfg = dict(
                workers=1,
                mastermind_exposure=10,
                worker_exposure=10,
                planner_calls=2,
                dependencies={"a": []},
            )
            catalog = {"a": {"objective": "fixed synthetic gate"}}
            pin = "d" * 64
            c = dict(
                original_sha256="e" * 64,
                brief="fixture",
                filtered_sha256=commission.digest(b"fixture"),
                async_policy_sha256="f" * 64,
                prior_report={
                    "results": [
                        dict(
                            choice="historic",
                            evidence_sha256=pin,
                            summary={"old_metric": 98765},
                        )
                    ]
                },
            )
            with contextlib.closing(sqlite3.connect(path)) as db:
                scheduler.initialize(db)
                token_usage.campaign_scope(db, 100)
                contract = commission.digest(
                    commission.encode([c, catalog, cfg, roles, 100, []])
                )
                db.execute("insert into async_runs values(?,?,NULL)", (key, contract))
                db.commit()
                master = scheduler.reserve(
                    db, key, "turn-1", roles["mastermind"], 10, 100, {"events": []}, 1
                )
                worker = scheduler.reserve(
                    db, key, "a", roles["worker"], 10, 100, {}, 1
                )
                for op in (master, worker):
                    token_usage.observe(
                        db, op, op, dict(input_tokens=4, output_tokens=2)
                    )
                event = dict(verdict="passed", patch_sha256="a" * 64)
                db.execute(
                    "update async_ops set phase='consumed' where id=?", (master,)
                )
                db.execute("update async_ops set phase='passed' where id=?", (worker,))
                db.execute(
                    "insert into async_events(job,state,detail) values(?,?,?)",
                    (worker, "passed", json.dumps(event)),
                )
                db.commit()
            packets = []

            def review(packet, charge, role):
                packets.append(packet)
                receipt = dict(
                    thread="review", usage=dict(input_tokens=4, output_tokens=2)
                )
                charge(receipt)
                return dict(choice="stop", prediction="review complete"), receipt

            for _ in range(2):
                with contextlib.closing(sqlite3.connect(path)) as db:
                    report = scheduler.run(
                        db,
                        path,
                        state,
                        c,
                        catalog,
                        cfg,
                        roles,
                        100,
                        review,
                        compact_recall=[],
                    )
                    self.assertEqual(report["codex_usage"]["known_tokens"], 18)
                    self.assertEqual(len(report["role_usage"]), 2)
                    self.assertEqual(len(report["events"]), 1)
            self.assertEqual(len(packets), 1)
            self.assertEqual(
                packets[0]["events"][0]["patch_sha256"], event["patch_sha256"]
            )
            self.assertEqual(packets[0]["events"][0]["verdict"], "passed")
            self.assertEqual(packets[0]["history"], {pin: "historic"})
            self.assertNotIn("old_metric", json.dumps(packets[0]))

    def test_wait_for_completion_and_soft_drain(self):
        for cap, expected_master_calls in ((500, 3), (60, 2)):
            with self.subTest(cap=cap), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "db"
                state = Path(tmp) / "tranche"
                state.mkdir()
                release = threading.Event()
                cfg = dict(
                    workers=2,
                    mastermind_exposure=10,
                    worker_exposure=10,
                    planner_calls=6,
                    dependencies={"a": [], "b": []},
                )
                roles = {r: selection(r) for r in ("worker", "mastermind")}
                turns = []

                def invoke(packet, account, profile):
                    if profile["role"] == "worker":
                        if not release.wait(3):
                            raise TimeoutError()
                        return {}, dict(
                            thread="worker",
                            usage=dict(input_tokens=62, output_tokens=1),
                        )
                    turns.append(packet)
                    if len(turns) == 2:
                        self.assertFalse(packet["events"])
                        threading.Timer(0.1, release.set).start()
                    if len(turns) == 3:
                        self.assertEqual(packet["events"][0]["state"], "passed")
                    return dict(
                        choice=["a", "wait", "stop"][len(turns) - 1],
                        prediction="fixture",
                    ), dict(
                        thread=str(len(turns)),
                        usage=dict(input_tokens=5, output_tokens=2),
                    )

                evidence = dict(
                    verdict="passed",
                    patch_sha256="a" * 64,
                    evaluator_sha256="b" * 64,
                    revision="fixture",
                    cases=1,
                )
                with (
                    contextlib.closing(sqlite3.connect(path)) as db,
                    patch.object(scheduler.task_catalog, "packet", return_value={}),
                    patch.object(
                        scheduler.task_catalog, "evaluate", return_value=evidence
                    ),
                ):
                    token_usage.campaign_scope(db, cap)
                    limit_policy.configure(db, "soft", cap)
                    report = scheduler.run(
                        db,
                        path,
                        state,
                        {},
                        {"a": {"objective": "test"}, "b": {"objective": "test"}},
                        cfg,
                        roles,
                        cap,
                        invoke,
                    )
                self.assertEqual(list(report["jobs"]), ["a"])
                self.assertEqual(report["events"][0]["state"], "passed")
                self.assertEqual(len(turns), expected_master_calls)

    def test_restart_ambiguous_invocation(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            token_usage.campaign_scope(self.db, 100)
            cfg = dict(
                workers=2,
                worker_exposure=10,
                mastermind_exposure=10,
                planner_calls=4,
                dependencies={},
            )
            roles = {r: selection(r) for r in ("worker", "mastermind")}
            contract = commission.digest(commission.encode([{}, {}, cfg, roles, 100]))
            self.db.execute(
                "insert into async_runs values(?,?,NULL)", (str(base), contract)
            )
            self.db.commit()
            scheduler.reserve(
                self.db, str(base), "interrupted", roles["worker"], 10, 100, {}, 2
            )
            result = scheduler.run(self.db, None, base, {}, {}, cfg, roles, 100, None)
            self.assertEqual(result["state"], "unresolved outcome")
            self.assertEqual(result["codex_usage"]["unknown_attempts"], 1)
            with self.assertRaises(RuntimeError):
                token_usage.reserve(self.db, "legacy", 100)


@unittest.skipUnless(
    os.getenv("ARC_RUN_PRODUCT_FIXTURE") == "1",
    "requires pinned offline CLI and product build inputs",
)
class ParallelCommission(unittest.TestCase):
    def test_real_transport_and_independent_evaluators(self):
        native = subprocess.run
        with (
            tempfile.TemporaryDirectory() as tmp,
            ThreadingHTTPServer(("127.0.0.1", 0), Responses) as server,
        ):
            base = Path(tmp)
            self.assertEqual(
                hashlib.sha256(Path(shutil.which("codex")).read_bytes()).hexdigest(),
                "fd23df981d9e8453e0ce40dd40017ea0d171bc46d78e47dde3ce793ee31d9d63",
            )
            catalog = commission.ROOT / "campaigns/jev/worker-catalog.json"
            policy = commission.ROOT / "campaigns/jev/async-policy.json"
            roles_file = base / "roles.json"
            roles_file.write_text(
                json.dumps(
                    {
                        "mastermind": {"model": "gpt-6.2-sol", "effort": "high"},
                        "worker": {"model": "gpt-6-luna", "effort": "low"},
                    }
                )
            )
            cfg = json.loads(policy.read_bytes())
            cfg.update(
                role_limits={"mastermind": 200000, "worker": 100000},
                job_limits={"job-cli-arity": 16000, "job-field-id": 20000},
            )
            policy = base / "policy.json"
            policy.write_text(json.dumps(cfg))
            args = [
                "commission",
                str(base),
                str(base / "tranche"),
                "--worker-only",
                "--compact-handoff",
                "--role-config",
                str(roles_file),
                "--token-limit",
                "500000",
                "--token-limit-mode",
                "soft",
                "--worker-catalog",
                str(catalog),
                "--worker-catalog-sha256",
                commission.digest(catalog.read_bytes()),
                "--async-policy",
                str(policy),
                "--async-policy-sha256",
                commission.digest(policy.read_bytes()),
            ]
            lock = threading.Lock()
            rendezvous = threading.Barrier(2)
            packets = []
            overlap = []
            server.routes = []

            def answer(request):
                # Recover the original JSON packet from the CLI's user message.
                packet = next(
                    json.loads(c["text"])
                    for m in reversed(request["input"])
                    if m.get("role") == "user"
                    for c in m["content"]
                    if c.get("text", "").startswith("{")
                )
                if "available" in packet:
                    with lock:
                        packets.append(packet)
                    choice = next(
                        (
                            k
                            for k in (
                                "job-field-id",
                                "job-cli-arity",
                                "job-field-scope",
                            )
                            if k in packet["available"]
                        ),
                        "stop",
                    )
                    return dict(choice=choice, prediction="fixed synthetic gate")
                if packet.get("field") != "scope":
                    with lock:
                        overlap.append(packet["decision_id"])
                    if len(overlap) == 2:
                        snap = scheduler.status(
                            base / "codex-campaign.sqlite3", base / "tranche"
                        )
                        self.assertEqual(snap["unreported_in_flight"], 2)
                        self.assertEqual(snap["unknown_outcomes"], 0)
                        self.assertEqual(snap["reserved_tokens"], 32000)
                    rendezvous.wait(timeout=40)
                out = dict(path=packet["path"], base_sha256=packet["base_sha256"])
                if "field" in packet:
                    out["replacement"] = (
                        'filter(|s| !s.is_empty() && (k != "'
                        + packet["field"]
                        + '" || !s.trim().is_empty()))'
                    )
                else:
                    out["guard"] = (
                        'if std::env::args().count() != 2 { return Err("usage".into()); }'
                    )
                return out

            server.answer = answer
            threading.Thread(target=server.serve_forever, daemon=True).start()

            def transport(cmd, **kwargs):
                if cmd[0] != commission.ROOT / "runner/preflight":
                    return native(cmd, **kwargs)
                self.assertEqual(cmd[1], "shared-plan")
                with tempfile.TemporaryDirectory() as home:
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
                            *cmd[2:],
                            "--sandbox",
                            "read-only",
                            "--json",
                            "--ephemeral",
                            "--skip-git-repo-check",
                            "-",
                        ],
                        cwd=home,
                        env={
                            "PATH": os.environ["PATH"],
                            "HOME": home,
                            "CODEX_HOME": home,
                        },
                        **kwargs,
                    )

            try:

                def invoke():
                    out = io.StringIO()
                    with (
                        patch.object(sys, "argv", args),
                        patch.object(commission, "brief", return_value="fixture"),
                        patch.object(commission.launcher, "preflight"),
                        patch.object(commission.launcher, "check_slot"),
                        patch.object(
                            commission.launcher,
                            "execute",
                            side_effect=lambda cmd, data, record: transport(
                                cmd, input=data, capture_output=True, timeout=350
                            ),
                        ),
                        contextlib.redirect_stdout(out),
                    ):
                        commission.main()
                    return json.loads(out.getvalue())

                report = invoke()
                self.assertEqual(
                    set(server.routes), {("gpt-6.2-sol", "high"), ("gpt-6-luna", "low")}
                )
                by_role = {r["role"]: r for r in report["role_usage"]}
                self.assertEqual(by_role["worker"]["cached_input_observed"], 27)
                self.assertEqual(by_role["worker"]["input_tokens"], 111)
                self.assertIsNone(by_role["worker"]["resolved_model"])
                self.assertEqual(len(overlap), 2)
                self.assertEqual(
                    packets[1]["jobs"]["job-field-id"]["state"], "invoking"
                )
                self.assertNotIn("job-field-scope", packets[1]["available"])
                self.assertTrue(
                    any(
                        e["task"] == "job-field-id" and e["state"] == "passed"
                        for e in packets[2]["events"]
                    )
                )
                self.assertTrue(all("00_contract" in packet for packet in packets))
                delivered = [
                    e["patch_sha256"] for packet in packets for e in packet["events"]
                ]
                self.assertCountEqual(
                    delivered, [e["patch_sha256"] for e in report["events"]]
                )
                self.assertEqual({e["state"] for e in report["events"]}, {"passed"})
                self.assertEqual(len(report["events"]), 3)
                for e in report["events"]:
                    self.assertEqual(
                        e["patch_sha256"],
                        commission.digest(
                            (
                                base / "tranche" / e["job_id"] / "candidate.patch"
                            ).read_bytes()
                        ),
                    )
                self.assertEqual(
                    report["codex_usage"], {"known_tokens": 336, "unknown_attempts": 0}
                )
                # Re-enter from a fresh interpreter, restoring the authoritative result and
                # projection without permitting the provider to be contacted.
                code = """from pathlib import Path
import sys
from unittest.mock import patch
from campaigns.jev import commission
with patch.object(commission.launcher,'check_slot'),patch.object(commission,'brief',return_value='fixture'),patch.object(commission,'plan',side_effect=AssertionError('unexpected provider invocation')):
    commission.main()
"""
                replay = native(
                    [sys.executable, "-c", code, *args[1:]],
                    capture_output=True,
                )
                self.assertEqual(replay.returncode, 0, replay.stderr.decode())
                self.assertEqual(report, json.loads(replay.stdout))
                self.assertEqual(len(server.routes), 7)
            finally:
                server.shutdown()
