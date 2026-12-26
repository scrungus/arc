import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import test_controller as base


class Jobs:
    def __init__(self):
        self.sent = []
        self.lost = False
        self.verdict = "passed"
        self.pending = False

    def dispatch(self, body):
        self.sent.append(body)
        return body["metadata"]["name"]

    def observe(self, body, uid):
        if self.lost:
            return "unknown", uid, None
        if self.pending:
            return "submitted", uid, None
        req = body["request"]
        from arc_lab.controller.storage import encode
        raw = encode(req)
        r = dict(
            operation=req["operation"],
            role=req["role"],
            binding=hashlib.sha256(raw).hexdigest(),
        )
        if getattr(self, "no_login", False):
            return (
                "completed",
                uid,
                dict(r, state="not_started", provider_status="login_required"),
            )
        if req["role"] == "grade":
            r.update(verdict=self.verdict, evidence={"tested": True})
        else:
            value = (
                dict(report="try indexing")
                if req["role"] == "mastermind"
                else dict(report="indexed", changes={"lookup.txt": "indexed\n"})
            )
            r.update(
                value=value,
                input_tokens=2,
                output_tokens=1,
                receipt=r["binding"],
                state="finished",
            )
        return "completed", uid, r


@unittest.skipUnless(
    os.getenv("ARC_TEST_POSTGRES") == "1", "disposable PostgreSQL required"
)
class Research(unittest.TestCase):
    connection = base.Controller.connection
    change = base.Controller.change

    def setUp(self):
        from contextlib import contextmanager

        from arc_lab.controller.live import Live
        from arc_lab.controller.repository import Repository

        base.Controller.setUp(self)
        from arc_lab.controller import execution

        def synthetic(row):
            return json.loads(os.getenv("TEST_GRANTS", "{}")).get(row["name"])

        self.enterContext(patch.object(execution, "grant_for", synthetic))
        self.enterContext(
            patch(
                "arc_lab.controller.resources.read_quota",
                return_value={
                    "hard": {"pods": "2", "limits.cpu": "8", "limits.memory": "16Gi"}
                },
            )
        )
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        repo = temp.name

        def git(*args):
            return subprocess.check_output(["git", "-C", repo, *args]).decode().strip()

        self.repo_path = Path(repo)
        self.git = git
        git("init", "-q", "-b", "main")
        Path(repo, "lookup.txt").write_text("linear\n")
        git("add", ".")
        git(
            "-c",
            "user.name=demo",
            "-c",
            "user.email=demo@test",
            "commit",
            "-qm",
            "start",
        )
        self.tip = git("rev-parse", "HEAD")
        git("branch", "arc/research")

        @contextmanager
        def opened(name, project):
            with tempfile.TemporaryDirectory() as root:
                yield Repository(root, repo, dict(PATH=os.environ["PATH"], HOME=root))

        self.jobs.live = Live(None)
        if not getattr(self, "mounted_jobs", False):
            from runner.exploration.campaign import simulate_jobs
            simulate_jobs(self.jobs.live)
        self.jobs.live.repository = opened
        self.runtime = self.jobs.live.agent = self.jobs.live.evaluator = Jobs()
        # Inline job doubles have no TLS endpoint. Simulate director tool calls
        # here. The mounted suite runs the real authenticated transaction.
        from arc_lab.controller import graph

        pending = graph.pending

        def fixture_pending(db, op, role):
            if not isinstance(self.runtime, Jobs) or role != "mastermind":
                return pending(db, op, role)
            if hasattr(self.runtime, "choice"):
                return [
                    dict(
                        kind="upstream:" + self.runtime.choice,
                        main=self.work()["spec"]["snapshot"]["main"],
                        body="review change",
                    )
                ]
            graph.add(
                db,
                "demo",
                dict(kind="investigation", title="index", body="try indexing"),
                role,
                op,
            )
            return []

        self.enterContext(patch.object(graph, "pending", fixture_pending))
        self.p = dict(
            repository="owner/demo",
            base=self.tip,
            package="a" * 40,
            paths=["lookup.txt"],
            evaluator="registry.lab/arc/evaluator@sha256:" + "b" * 64,
            reserve=5,
            model="demo",
            effort="low",
            objective="test",
            budget=10,
            turns=1,
        )
        for m in [
            patch("arc_lab.controller.live.registration", return_value=True),
            patch.dict(
                os.environ,
                ARC_SUBSCRIPTION_IMAGE="registry.lab/arc/subscription@sha256:"
                + "a" * 64,
                ARC_CHECKS_IMAGE=self.p["evaluator"],
                TEST_GRANTS=json.dumps({"demo": self.p}),
            ),
        ]:
            m.start()
            self.addCleanup(m.stop)
        # Exactly one three-token planner and one three-token worker.
        self.change("create", mode="subscription", package="a" * 40, model="demo",
                    budget=getattr(self, "initial_budget", 6))
        self.change("approve", revision=1)

    def work(self):
        return self.db.execute("SELECT * FROM arc_work").fetchone()

    def run_cycle(self):
        for _ in range(14):
            self.leader.tick()

    def test_snapshot_releases_locks_and_observes_pause(self):
        from arc_lab.controller.repository import Repository

        self.leader.reserve()
        other = self.connection()
        other.execute("SET lock_timeout='250ms'")
        original = Repository.snapshot

        def pause(repo, *args, **kwargs):
            with other.transaction():
                other.execute("SELECT * FROM arc_version FOR UPDATE")
                other.execute(
                    "UPDATE arc_campaign SET desired='paused' WHERE name='demo'"
                )
            return original(repo, *args, **kwargs)

        with patch.object(Repository, "snapshot", pause):
            self.jobs.live.advance(self.leader, self.work()["operation"])
        self.assertNotIn("snapshot", self.work()["spec"])
        self.assertFalse(self.db.execute("SELECT * FROM arc_upstream").fetchall())
        self.assertFalse(self.runtime.sent)

    def test_dashboard_queries_bounded_by_section(self):
        from unittest.mock import Mock

        proxy = Mock(wraps=self.db)
        self.assertEqual(len(self.control.campaigns(proxy)), 1)
        queries = proxy.execute.call_count
        self.db.execute(
            """INSERT INTO arc_campaign(name,repository,package,mode,config,budget,spent,blockers)
            SELECT 'demo'||s,repository||s,package,mode,config,budget,spent,blockers
            FROM arc_campaign CROSS JOIN generate_series(2,10) s WHERE name='demo'"""
        )
        proxy.reset_mock()
        self.assertEqual(len(self.control.campaigns(proxy)), 10)
        self.assertEqual(proxy.execute.call_count, queries)

    def test_resume_across_subscription_upgrade(self):
        self.change("pause", revision=2)
        image = "registry.lab/arc/subscription@sha256:" + "c" * 64
        with patch.dict(os.environ, ARC_SUBSCRIPTION_IMAGE=image):
            self.change("resume", revision=3)
            self.assertIsNotNone(self.leader.reserve())
            self.assertEqual(self.work()["spec"]["live"]["image"], image)

    def test_resume_rejects_changed_grader(self):
        self.change("pause", revision=2)
        changed = dict(self.p, evaluator="registry.lab/arc/evaluator@sha256:" + "c" * 64)
        with patch.dict(os.environ, TEST_GRANTS=json.dumps({"demo": changed})):
            with self.assertRaises(ValueError):
                self.change("resume", revision=3)

    def test_budget_replaces_import_and_policy_limits(self):
        self.change("pause", revision=2)
        self.db.execute("UPDATE arc_campaign SET spent=5,ceiling=9")
        row = self.change("budget", revision=3, budget=30)
        self.assertIsNone(row["ceiling"])
        self.assertEqual(row["desired"], "paused")
        self.assertEqual(self.control.campaigns(self.db)[0]["admission"]["remaining"], 25)
        self.change("resume", revision=4)
        self.assertIsNotNone(self.leader.reserve())

    def test_dashboard_admission(self):
        self.change("pause", revision=2)
        self.db.execute("UPDATE arc_campaign SET spent=4,ceiling=9,budget=10")
        (row,) = self.control.campaigns(self.db)
        self.assertTrue(row["eligible"])
        self.assertEqual(row["admission"], dict(required=1, remaining=5, issues=[]))
        self.db.execute("UPDATE arc_campaign SET config='{}',spent=11,unknowns=1")
        (row,) = self.control.campaigns(self.db)
        self.assertFalse(row["eligible"])
        checks = row["admission"]
        self.assertEqual((checks["required"], checks["remaining"]), (1, -2))
        for field in ("model", "objective", "receipts"):
            self.assertIn(field, " ".join(checks["issues"]))

    def test_per_agent_models_are_approved_and_dispatched(self):
        from arc_lab.controller import live, storage

        self.change("pause", revision=2)
        os.environ["TEST_GRANTS"] = json.dumps({"demo": dict(self.p, resources={})})
        profiles = dict(
            mastermind=dict(model="planner", effort="high"),
            worker=dict(model="builder", effort="low"),
            analist=dict(model="critic", effort="xhigh"),
        )
        for bad in (
            {"agent_models": {}},
            {"agent_models": dict(profiles, other=profiles["worker"])},
            {"agent_models": dict(profiles, analist=None)},
            {"agent_models": dict(profiles, worker=dict(model="--flag", effort="low"))},
            {
                "agent_models": dict(
                    profiles, analist=dict(model="critic", effort="light")
                )
            },
            {"agent_models": profiles, "effort": "medium"},
            {"effort": "invalid"},
            {"effort": None},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.change("configure", revision=3, model="planner", **bad)
        self.change("configure", revision=3, model="planner", agent_models=profiles)
        row = self.control.campaigns(self.db)[0]
        self.assertEqual(row["config"]["agent_models"], profiles)
        self.assertEqual(row["execution_policy"]["agent_models"], profiles)
        self.assertIsNone(row["approved"])
        with patch("arc_lab.controller.resources.check_quota"):
            self.change("approve", revision=4)
            self.run_cycle()
        packets = [body["request"] for body in self.runtime.sent[:2]]
        self.assertEqual(
            [(x["role"], x["model"], x["effort"]) for x in packets],
            [("mastermind", "planner", "high"), ("worker", "builder", "low")],
        )
        spec = self.work()["spec"]
        policy = spec["live"]
        binding = storage.approval_digest(policy)
        spec["methodology"] = "analist"
        request = live.packet(spec, "worker")
        self.assertEqual(
            (request["role"], request["model"], request["effort"]),
            ("worker", "critic", "xhigh"),
        )
        spec["methodology"] = "replication"
        self.assertEqual(live.packet(spec, "worker")["model"], "builder")
        policy["agent_models"]["analist"]["effort"] = "medium"
        self.assertNotEqual(storage.approval_digest(policy), binding)

    def test_shared_reasoning_and_catalogue_validation(self):
        from arc_lab.controller import catalog, execution

        self.change("pause", revision=2)
        os.environ["TEST_GRANTS"] = json.dumps({"demo": dict(self.p, resources={})})
        catalog.request(self.db)
        self.db.execute(
            """UPDATE arc_catalog SET models=ARRAY['demo'], efforts='{"demo":["medium","high"]}'::jsonb"""
        )
        with self.assertRaisesRegex(ValueError, "supported reasoning"):
            self.change("configure", revision=3, model="demo", effort="low")
        self.change("configure", revision=3, model="demo", effort="high")
        row = self.control.campaigns(self.db)[0]
        expected = {
            role: dict(model="demo", effort="high") for role in execution.AGENTS
        }
        self.assertEqual(row["execution_policy"]["agent_models"], expected)
        self.change("configure", revision=4, model="demo", objective="updated")
        self.assertEqual(self.control.campaigns(self.db)[0]["config"]["effort"], "high")
        self.change("configure", revision=5, model="demo", agent_models=expected)
        self.change("configure", revision=6, model="demo", effort="medium")
        row = self.control.campaigns(self.db)[0]
        self.assertNotIn("agent_models", row["config"])
        self.assertEqual(
            row["execution_policy"]["agent_models"]["analist"]["effort"], "medium"
        )

    def test_role_policy_and_analytics(self):
        from arc_lab.controller import analytics, graph
        import uuid

        self.change("pause", revision=2)
        self.p.update(model="gpt-6.3-astra", effort="medium", worker_effort="low")
        os.environ["TEST_GRANTS"] = json.dumps({"demo": self.p})
        self.change("configure", revision=3, model=self.p["model"], turns=1)
        self.change("approve", revision=4)
        self.run_cycle()
        packets = [body["request"] for body in self.runtime.sent[:2]]
        self.assertEqual(
            [(x["role"], x["model"], x["effort"]) for x in packets],
            [
                ("mastermind", "gpt-6.3-astra", "medium"),
                ("worker", "gpt-6.3-astra", "low"),
            ],
        )
        data = graph.view(self.db, "demo")
        report = next(n for n in data["nodes"] if n["kind"] == "report")
        self.assertEqual(len(report["invocations"]), 2)
        self.assertEqual([a["tokens"] for a in report["invocations"]], [3, 3])
        worker = next(r for r in data["profiles"] if r["role"] == "worker")
        self.assertEqual(worker["combined_tokens"], 6)
        self.assertEqual(
            (worker["attempts"], worker["passed"], worker["tokens"]), (1, 1, 3)
        )
        self.assertNotIn("profiles", graph.view(self.db, "demo", dashboard=False))
        # Reconstruct a failed earlier attempt on the same direction.
        op = uuid.uuid4()
        self.db.execute(
            """INSERT INTO arc_work(operation,campaign,generation,spec,state)
              VALUES (%s,'demo',1,'{}','failed')""",
            (op,),
        )
        self.db.execute(
            """INSERT INTO arc_turn(operation,role,slot,spec,state,requested_model,effort,investigation,receipt)
             SELECT %s,role,slot,'{}','failed',requested_model,effort,investigation,
             '{"telemetry":{"weekly_points":0,"reconnects":2}}'
             FROM arc_turn WHERE role='worker'""",
            (op,),
        )
        self.db.execute(
            """INSERT INTO arc_usage VALUES ('demo',%s,'worker',7,'{}')""",
            (str(op) + ":worker",),
        )

        def profile():
            return next(
                r for r in analytics.profiles(self.db, "demo") if r["role"] == "worker"
            )

        w = profile()
        self.assertEqual(
            (w["tasks"], w["attempts"], w["failed"], w["tokens"], w["passed"]),
            (1, 2, 1, 10, 1),
        )
        self.assertEqual((w["points"], w["samples"], w["reconnects"]), (0, 1, 2))
        self.db.execute("UPDATE arc_turn SET effort='medium' WHERE operation=%s", (op,))
        self.assertEqual(profile()["model"], "mixed")
        self.db.execute(
            "DELETE FROM arc_usage WHERE operation=%s", (str(op) + ":worker",)
        )
        self.assertEqual(profile()["missing"], 1)

    def test_legacy_profiles(self):
        from arc_lab.controller import storage, live

        self.run_cycle()
        self.db.execute(
            "UPDATE arc_turn SET requested_model=NULL,effort=NULL,investigation=NULL"
        )
        # Recreate the pre-ledger deployment used by this upgrade fixture.
        self.db.execute(
            "DROP TABLE arc_schema_migration; ALTER TABLE arc_message DROP COLUMN receipt_checked_at, DROP COLUMN unverified_delivery"
        )
        storage.migrate(self.db)
        storage.migrate(self.db)
        rows = self.db.execute("SELECT * FROM arc_invocation ORDER BY role").fetchall()
        self.assertEqual(
            [(r["requested_model"], r["effort"], r["telemetry"]) for r in rows],
            [("demo", "low", None)] * 2,
        )
        self.assertTrue(rows[1]["investigation"])
        self.p["worker_effort"] = "light"
        os.environ["TEST_GRANTS"] = json.dumps({"demo": self.p})
        with self.assertRaisesRegex(ValueError, "reasoning level"):
            live.policy(self.db.execute("SELECT * FROM arc_campaign").fetchone())

    def test_planner_gets_capacity_and_empty_source_flags(self):
        self.runtime.pending = True
        for _ in range(3):
            self.leader.tick()
        context = self.work()["spec"]["context"]
        self.assertEqual(context["capacity"]["budget"], 6)
        self.assertEqual(context["capacity"]["inference"]["occupied"], 1)
        self.assertFalse(context["has_claims"])
        self.assertFalse(context["has_observations"])

    def test_restart(self):
        self.runtime.pending = True
        for _ in range(3):
            self.leader.tick()
        self.db.close()
        self.db = self.connection()
        self.leader = self.control.Coordinator(self.db, "B", self.jobs)
        self.runtime.pending = False
        self.run_cycle()
        self.assertEqual(self.work()["state"], "finished")
        self.assertEqual(len(self.runtime.sent), 3)
        self.assertEqual(self.git("show", "arc/research:lookup.txt"), "indexed")
        self.assertEqual(self.git("show", "main:lookup.txt"), "linear")
        self.assertEqual(self.control.campaigns(self.db)[0]["spent"], 6)

    def test_week_uses_receipts_not_search_matches(self):
        from arc_lab.controller import graph

        self.run_cycle()
        week = graph.view(self.db, "demo", q="nohits")["week"]
        self.assertEqual(len(week), 7)
        self.assertEqual(sum(d["tokens"] for d in week), 6)
        self.assertEqual(sum(d["receipts"] for d in week), 2)
        self.assertEqual(sum(d["accepted"] for d in week), 1)
        self.assertEqual(sum(d["evaluations"] for d in week), 1)
        self.assertEqual(sum(d["unresolved"] for d in week), 0)
        self.assertNotIn("week", graph.view(self.db, "demo", dashboard=False))

    def move_main(self, content):
        (self.repo_path / "lookup.txt").write_text(content)
        self.git(
            "-c",
            "user.name=T",
            "-c",
            "user.email=t@test",
            "commit",
            "-qam",
            "main update",
        )
        return self.git("rev-parse", "HEAD")

    def upstream(self, choice, content):
        self.runtime.choice = choice
        main = self.move_main(content)
        self.run_cycle()
        row = self.control.campaigns(self.db)[0]["upstream"]
        self.assertEqual(row["observed"], main)
        self.assertEqual(row["reviewed"], main)
        self.assertEqual(row["action"], choice)
        self.assertEqual(self.git("rev-parse", "main"), main)
        if choice == "defer":
            self.assertEqual(row["integrated"], self.tip)
            self.assertEqual(self.git("rev-parse", "arc/research"), self.tip)
            self.assertEqual(len(self.runtime.sent), 1)
        else:
            self.assertEqual(self.work()["state"], "finished")
            self.assertEqual(row["integrated"], main)
            self.assertEqual(self.git("rev-parse", "arc/research^2"), main)
            self.assertEqual(self.git("show", "arc/research:lookup.txt"), "indexed")
            self.assertEqual(len(self.runtime.sent), 3)

    def test_personal_publication(self):
        self.enterContext(patch("arc_lab.controller.incidents.delay",return_value=0))
        import sqlite3
        from provisioner.ledger import publish
        from provisioner.planner import Binding
        from provisioner.publication import publish_accepted
        from unittest.mock import Mock

        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        stack, uid, policy = "u"+"1"*19, "alice", "a"*64
        binding = Binding(uid,stack,uid,42,True)
        grant = dict(stack=stack, campaign="demo", policy=policy, paths=["lookup.txt"],
                     target=dict(owner=42, installation=1, repository=2, full_name="owner/demo"))
        grants = dict(reserved=["owner/other"],products=[grant])
        bindings = {uid:binding}
        def load():
            return grants, bindings
        with patch.object(self.jobs.live, "send_candidate") as sent:
            self.run_cycle()
            row = self.db.execute("SELECT publication_request FROM arc_review").fetchone()
            request = row["publication_request"]
            self.assertEqual(self.git("rev-parse","arc/research"),self.tip)
            sent.assert_called_once()
            self.assertEqual(sent.call_args.args[1], request)
            grant["policy"] = self.db.execute("SELECT approval_binding FROM arc_campaign").fetchone()["approval_binding"]
            self.assertEqual(request["policy"], grant["policy"])
            def execute(a,changes,current):
                with self.jobs.live.repository("demo","owner/demo") as repo:
                    return publish_accepted(repo,a,changes,current)
            transport = Mock(side_effect=execute)
            review = publish(db,load,stack,request,None,transport)["review"]
            with self.assertRaises(PermissionError):
                publish(db,load,stack,dict(request,changes={}),review,transport)
            grants["reserved"].append("OWNER/Demo")
            with self.assertRaises(PermissionError):
                publish(db,load,stack,request,review,transport)
            grants["reserved"].pop()
            bindings.clear()
            with self.assertRaises(PermissionError):
                publish(db,load,stack,request,review,transport)
            bindings[uid]=binding
            transport.assert_not_called()
            for _ in range(2):
                publish(db,load,stack,request,review,transport)
            transport.assert_called_once()
            self.run_cycle()
            self.assertEqual(self.work()["state"],"finished")
            self.assertEqual(self.git("rev-parse","arc/research"),request["commit"])
            self.assertEqual(self.git("rev-parse","main"),self.tip)

    def test_lost_publication_response(self):
        self.enterContext(patch("arc_lab.controller.incidents.delay",return_value=0))
        from arc_lab.controller.repository import Repository

        publish = Repository.publish
        pushes = []

        def dropped(repo, base, candidate):
            pushes.append(candidate)
            publish(repo, base, candidate)
            raise subprocess.TimeoutExpired("push", 45)

        with patch.object(Repository, "publish", dropped):
            self.upstream("merge", "indexed\n")
        self.assertEqual(pushes, [self.git("rev-parse", "arc/research")])

    def test_upstream_wrong_merge_bytes(self):
        self.runtime.choice = "merge"
        self.move_main("not the worker result\n")
        self.run_cycle()
        self.assertEqual(self.work()["state"], "failed")
        self.assertEqual(self.git("rev-parse", "arc/research"), self.tip)
        self.assertEqual(len(self.runtime.sent), 2)

    def test_upstream_merge(self):
        self.upstream("merge", "indexed\n")

    def test_upstream_adapt(self):
        self.upstream("adapt", "new lookup\n")

    def test_upstream_defer(self):
        self.upstream("defer", "pending\n")

    def test_upstream_delegate(self):
        self.git("switch", "-q", "arc/research")
        self.tip = self.move_main("different research\n")
        self.git("switch", "-q", "main")
        self.p["base"] = self.tip
        os.environ["TEST_GRANTS"] = json.dumps({"demo": self.p})
        self.change("pause", revision=2)
        self.change("approve", revision=3)
        self.upstream("delegate", "different upstream\n")

    def test_stale_main_before_publish(self):
        self.runtime.pending = True
        for _ in range(3):
            self.leader.tick()
        self.move_main("changed while busy\n")
        self.runtime.pending = False
        self.run_cycle()
        self.assertEqual(self.git("rev-parse", "arc/research"), self.tip)
        self.assertEqual(self.work()["state"], "finished")

    def test_promotion_preflight_never_publishes(self):
        from arc_lab.controller import enrollment

        self.run_cycle()
        refs = dict(
            repository="owner/demo",
            research=self.git("rev-parse", "arc/research"),
            main=self.tip,
        )
        with (
            patch.object(enrollment, "verify", return_value=refs),
            patch.object(enrollment, "open_repository", self.jobs.live.repository),
        ):
            check = enrollment.promotion_check(self.db, "demo")
            self.assertEqual(check["stage"], "benchmark_required")
            self.assertFalse(check["snapshot_exists"] or check["publishable"])
            self.assertEqual(check["files"], 1)
            self.assertNotIn("indexed", str(check))
            self.assertEqual(self.git("branch", "--list", "arc/proposal-*"), "")
            refs["main"] = self.move_main("changed\n")
            self.assertEqual(
                enrollment.promotion_check(self.db, "demo")["stage"], "blocked"
            )

    def test_mounted_preflight(self):
        from arc_lab.controller import enrollment

        self.change("pause", revision=2)
        self.tip = self.move_main("x" * 110000)
        self.git("branch", "-f", "arc/research", self.tip)
        policy = dict(self.p, base=self.tip, transport="mounted-v1")
        refs = dict(repository="owner/demo", research=self.tip, main=self.tip)
        with (
            patch.object(enrollment, "verify", return_value=refs),
            patch.object(enrollment, "open_repository", self.jobs.live.repository),
            patch.dict(
                os.environ,
                TEST_GRANTS=json.dumps({"demo": policy}),
            ),
        ):
            result = enrollment.preflight(self.db, "demo")
            self.assertGreater(result["workspace_bytes"], 90000)
            self.assertTrue(result["eligible"])
            policy["workspace_bytes"] = 4096
            os.environ["TEST_GRANTS"] = json.dumps({"demo": policy})
            self.assertFalse(enrollment.preflight(self.db, "demo")["eligible"])
            self.assertIsNone(self.work())

    @patch(
        "arc_lab.controller.resources.read_quota",
        return_value={
            "hard": {"pods": "2", "limits.cpu": "8", "limits.memory": "16Gi"}
        },
    )
    def test_resource_policy(self, quota):
        self.change("pause", revision=2)
        policy = dict(self.p, transport="mounted-v1", resources=dict(cpu_milli=500))
        with patch.dict(
            os.environ,
            TEST_GRANTS=json.dumps({"demo": policy}),
        ):
            with self.assertRaises(ValueError):
                self.change(
                    "configure", revision=3, model="demo", resources={"cpu_milli": 501}
                )
            self.change(
                "configure", revision=3, model="demo", resources={"cpu_milli": 200}
            )
            row = self.control.campaigns(self.db)[0]
            quota.assert_called_once_with("arc-evaluation", "evaluation")
            self.assertEqual(row["capacity"]["effective"]["cpu_milli"], 200)
            self.assertEqual(row["capacity"]["ceiling"]["cpu_milli"], 500)
            self.assertIsNone(row["approved"])
            self.assertEqual(row["desired"], "paused")

    def test_capacity(self):
        from arc_lab.controller import capacity

        self.assertEqual(capacity.profile(self.db)["status"], "unverified")
        self.runtime.lost = True
        self.run_cycle()
        self.assertEqual(capacity.profile(self.db)["status"], "unknown")
        self.db.execute(
            """UPDATE arc_turn SET receipt='{"provider_status":"rate_limited","private":"secret"}'"""
        )
        status = capacity.profile(self.db)
        self.assertEqual(status["status"], "rate_limited")
        self.assertNotIn("secret", str(status))
        self.assertIn("blocked", status["action"])
        op = self.work()["operation"]
        self.db.execute(
            """INSERT INTO arc_gpu_event(operation,phase,observed)
            VALUES (%s,'queued',now()-interval '20 seconds'),(%s,'running',now())""",
            (op, op),
        )
        self.assertEqual(capacity.gpu(self.db)[0]["wait_seconds"], 20)

    def test_unresolved_turn_cannot_request_recovery(self):
        from uuid import uuid4

        from arc_lab.controller import capacity, recovery

        self.runtime.lost = True
        self.run_cycle()
        p = capacity.profile(self.db)
        self.assertEqual(p["state"], "unknown")
        self.assertIsNone(recovery.view(self.db, dict(p, status="expired_session")))
        with self.assertRaises(ValueError):
            recovery.request(
                self.db,
                dict(observed=str(p["updated"]), request=str(uuid4())),
                "test",
            )
        self.assertEqual(
            self.db.execute("SELECT count(*) as n FROM arc_refresh").fetchone()[
                "n"
            ],
            0,
        )

    def test_expired_session_renews_once_before_manual_recovery(self):
        from arc_lab.controller import capacity, recovery

        self.runtime.no_login = True
        self.run_cycle()
        self.db.execute("""UPDATE arc_turn SET receipt=jsonb_set(receipt,
             '{provider_status}','"expired_session"') WHERE state='failed'""")
        profile = capacity.profile(self.db)
        self.assertEqual(profile["status"], "expired_session")
        self.assertFalse(recovery.view(self.db, profile)["allowed"])
        self.leader.tick()
        record = self.db.execute("SELECT * FROM arc_refresh").fetchone()
        self.assertEqual(record["source"], "automatic")
        with patch.object(self.runtime, "dispatch", return_value="first") as sent:
            self.leader.tick()
            self.db.close()
            self.db = self.connection()
            self.leader = self.control.Coordinator(self.db, "next", self.jobs)
            key = record["job"]["metadata"]["annotations"]["arc.io/spec"]
            with patch.object(
                self.runtime,
                "observe",
                return_value=(
                    "completed",
                    "first",
                    dict(binding=key, status="unavailable"),
                ),
            ):
                self.leader.tick()
            self.assertFalse(recovery.view(self.db, profile)["allowed"])
            self.db.execute(
                "UPDATE arc_refresh SET updated=now()-interval '6 minutes'"
            )
            self.leader.tick()
            self.assertTrue(recovery.view(self.db, profile)["allowed"])
            sent.assert_called_once()
            self.assertEqual(
                self.db.execute("SELECT count(*) AS n FROM arc_refresh").fetchone()[
                    "n"
                ],
                1,
            )
            self.assertEqual(
                self.control.campaigns(self.db)[0]["desired"], "paused"
            )

    def test_model_catalog(self):
        from arc_lab.controller import catalog

        self.assertIsNone(catalog.request(self.db)["models"])
        self.assertTrue(catalog.tick(self.leader))
        self.assertIsNone(catalog.request(self.db)["models"])
        (job,) = self.runtime.sent
        key = job["metadata"]["annotations"]["arc.io/spec"]
        agent = job["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(agent["args"], ["models-v1", key])
        self.assertNotIn("procMount", agent["securityContext"])
        result = dict(
            binding=key,
            models=["demo", "extra"],
            private="discard",
            efforts={
                "demo": ["high", "low", "private"],
                "hidden": ["medium"],
                "subscription-default": ["low"],
            },
        )
        with patch.object(
            self.runtime, "observe", return_value=("completed", "uid", result)
        ):
            self.assertFalse(catalog.tick(self.leader))
        self.assertEqual(
            catalog.request(self.db),
            dict(
                models=["demo", "extra"],
                efforts={"demo": ["low", "high"], "subscription-default": ["low"]},
            ),
        )
        self.assertFalse(catalog.tick(self.leader))
        self.assertIsNone(self.work())
        self.db.execute(
            "UPDATE arc_catalog SET updated=now()-interval '16 minutes'"
        )
        self.assertIsNone(catalog.request(self.db)["models"])
        self.assertTrue(catalog.tick(self.leader))
        with patch.object(
            self.runtime, "observe", return_value=("completed", "uid", result)
        ):
            self.assertFalse(catalog.tick(self.leader))
        self.assertEqual(catalog.request(self.db), dict(models=[]))

    def test_refresh_request_is_fenced(self):
        from uuid import uuid4

        from arc_lab.controller import capacity, recovery

        self.runtime.no_login = True
        self.run_cycle()
        p = capacity.profile(self.db)
        data = dict(observed=str(p["updated"]), request=str(uuid4()))
        with self.assertRaises(ValueError):
            recovery.request(self.db, dict(data, observed="old"), "test")
        for _ in range(2):
            self.assertEqual(
                recovery.request(self.db, data, "test")["status"], "queued"
            )
        with self.assertRaises(ValueError):
            recovery.request(self.db, dict(data, request=str(uuid4())), "test")
        with patch.object(
            self.runtime, "dispatch", side_effect=OSError("response lost")
        ) as sent:
            self.leader.tick()
            job = sent.call_args.args[0]
            key = job["metadata"]["annotations"]["arc.io/spec"]
            self.assertEqual(
                job["spec"]["template"]["spec"]["containers"][0]["args"],
                ["refresh-v1", key],
            )
            self.db.close()
            self.db = self.connection()
            self.leader = self.control.Coordinator(self.db, "B", self.jobs)
            with patch.object(
                self.runtime,
                "observe",
                return_value=(
                    "completed",
                    "job",
                    dict(binding=key, status="account_detected"),
                ),
            ):
                self.leader.tick()
            sent.assert_called_once()
        self.assertEqual(
            recovery.request(self.db, data, "test")["status"], "account_detected"
        )
        self.assertFalse(recovery.view(self.db, p)["allowed"])
        row = self.control.campaigns(self.db)[0]
        self.assertEqual(
            (row["desired"], row["unknowns"], row["spent"]), ("paused", 0, 0)
        )

    def test_login_required_before_launch(self):
        from arc_lab.controller import capacity

        self.runtime.no_login = True
        self.run_cycle()
        self.assertEqual(self.work()["state"], "failed")
        profile = capacity.profile(self.db)
        self.assertEqual(profile["status"], "login_required")
        self.assertIsNone(profile["verified"])
        row = self.control.campaigns(self.db)[0]
        self.assertEqual(
            (row["desired"], row["spent"], row["unknowns"]), ("paused", 0, 0)
        )
        self.assertEqual(len(self.runtime.sent), 1)

    def test_missing(self):
        self.runtime.lost = True
        self.run_cycle()
        self.assertEqual(len(self.runtime.sent), 1)
        self.assertEqual(self.work()["state"], "unknown")
        self.assertEqual(self.control.campaigns(self.db)[0]["unknowns"], 1)

    def test_measurement(self):
        self.runtime.verdict = "measured"
        self.run_cycle()
        self.assertEqual(self.work()["state"], "finished")
        self.assertEqual(self.git("rev-parse", "arc/research"), self.tip)

    def test_resume_without_first_dispatch_is_a_wakeup(self):
        op = self.leader.reserve()
        self.change("pause", revision=2)
        self.leader.reconcile(op)
        self.assertEqual(self.work()["state"], "failed")
        self.change("resume", revision=3)
        self.run_cycle()
        self.assertEqual(self.control.campaigns(self.db)[0]["spent"], 6)
        self.assertEqual(len(self.runtime.sent), 3)

    def test_policy_change(self):
        os.environ["TEST_GRANTS"] = "{}"
        self.run_cycle()
        self.assertIsNone(self.work())

    def test_pause_during_turn(self):
        self.runtime.pending = True
        for _ in range(3):
            self.leader.tick()
        self.change("pause", revision=2)
        self.runtime.pending = False
        self.run_cycle()
        self.assertEqual(len(self.runtime.sent), 1)
        self.assertEqual(self.control.campaigns(self.db)[0]["spent"], 3)

    def test_reviewed_package_binding(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        from arc_lab.controller import enrollment

        self.change("pause", revision=2)
        args = SimpleNamespace(
            name="demo",
            revision=3,
            package="a" * 40,
            reason="review",
            evidence="a" * 64,
        )
        repo = MagicMock()
        repo.git.return_value = b'{"api":1,"name":"demo","evaluator":"demo@1"}'
        refs = dict(repository="owner/demo", research=self.tip)
        with (
            patch.object(enrollment, "verify", return_value=refs),
            patch.object(enrollment, "open_repository") as opened,
        ):
            opened.return_value.__enter__.return_value = repo
            self.assertEqual(enrollment.bind_package(self.db, args)["revision"], 4)
            with self.assertRaises(ValueError):
                enrollment.bind_package(self.db, args)
        row = self.control.campaigns(self.db)[0]
        self.assertIsNone(row["approved"])
        self.assertEqual(row["desired"], "paused")

    def overlapping(self, budget, turns):
        self.p.update(budget=budget, turns=turns)
        os.environ["TEST_GRANTS"] = json.dumps({"demo": self.p})
        self.change("pause", revision=2)
        self.change(
            "configure", revision=3, model="demo", objective="test", turns=turns
        )
        self.change("budget", revision=4, budget=budget)
        self.change("approve", revision=5)
        self.jobs.live.evaluator = Jobs()
        self.jobs.live.evaluator.pending = True

    def test_legacy_trial_count_does_not_pause_or_block_new_work(self):
        self.overlapping(100, 1)
        self.db.execute("""UPDATE arc_campaign SET config=config||'{"turns":1}'::jsonb""")
        for _ in range(30):
            self.leader.tick()
        self.assertEqual(len(self.runtime.sent), 3)
        self.assertEqual(self.control.campaigns(self.db)[0]["desired"], "running")

    def test_budget_does_not_cancel_approved_pending_grade(self):
        self.overlapping(6, 2)
        self.run_cycle()
        self.assertEqual(self.control.campaigns(self.db)[0]["desired"], "running")
        self.assertEqual(len(self.runtime.sent), 2)
        self.jobs.live.evaluator.pending = False
        self.run_cycle()
        self.assertEqual(self.git("show", "arc/research:lookup.txt"), "indexed")
        self.assertEqual(self.control.campaigns(self.db)[0]["desired"], "paused")

    def test_no_self_wakeup_while_empty_frontier_awaits_grade(self):
        self.overlapping(100, 10)
        for _ in range(30):
            self.leader.tick()
        # First director + worker, then one decision coalescing their findings.
        # That decision proposes the same task, already claimed and pending.
        self.assertEqual(len(self.runtime.sent), 3)
        self.assertEqual(len(self.jobs.live.evaluator.sent), 1)
        self.assertEqual(self.control.campaigns(self.db)[0]["spent"], 9)

    def test_pre_upgrade_migration_refuses_legacy_inflight_work(self):
        from arc_lab.controller import storage

        op = self.leader.reserve()
        self.db.execute(
            "UPDATE arc_work SET spec=jsonb_set(spec,'{director_version}','5') WHERE operation=%s",
            (op,),
        )
        with self.assertRaisesRegex(ValueError, "drain legacy"):
            storage.migrate(self.db)
        self.db.execute(
            "UPDATE arc_work SET spec=spec-'director_version' WHERE operation=%s", (op,)
        )
        with self.assertRaisesRegex(ValueError, "drain legacy"):
            storage.migrate(self.db)
        self.assertEqual(self.work()["state"], "reserved")
