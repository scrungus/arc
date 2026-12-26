import base64
import json
import os
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import test_live_controller as live

from arc_lab.controller import mounted, transfer
from arc_lab.controller import workspace as ws


def uid():
    return str(uuid.uuid4())


class Cluster:
    def __init__(self):
        self.workspace = self
        self.started = set()
        self.sent = {}
        self.ids = {}
        self.requests = {}
        self.results = {}
        self.corrupt = False
        self.lost = True

    def claims(self, row, create):
        key = row["manifest"]
        if create:
            self.ids.setdefault(key, (uid(), uid()))
        return self.ids[key]

    def prepare(self, row, raw, files):
        with (
            tempfile.TemporaryDirectory() as d,
            patch.object(transfer, "ROOT", Path(d)),
            patch.object(mounted, "INPUT", Path(d)),
        ):
            transfer.prepare(
                transfer.packet(raw, files), str(row["workspace"]), row["manifest"]
            )
            req = mounted.read(row["manifest"], (row["role"],))
            artifact = Path(d) / "tree/artifacts/sample.bin"
            if row["role"] == "worker":
                ws.require(artifact.read_bytes() == bytes(range(256)))
            else:
                ws.require(not artifact.exists())
            self.requests[row["manifest"]] = req
        return True

    def dispatch(self, body):
        key = body["metadata"]["annotations"]["arc.io/spec"]
        assert key not in self.sent
        self.sent[key] = uid()
        if self.lost:
            self.lost = False
            raise OSError("connection dropped after Job creation")
        return self.sent[key]

    def observe(self, body, original):
        key = body["metadata"]["annotations"]["arc.io/spec"]
        request = self.requests[key]
        assert original in (None, self.sent[key])
        assert body["spec"]["template"]["spec"]["containers"][0]["args"] == [
            "mounted-v1",
            key,
        ]
        assert "linear" not in json.dumps(body)
        _, _, record = live.Jobs().observe(dict(request=request), self.sent[key])
        if "promotion" in request and not getattr(self, "smoke", False):
            record["evidence"] = dict(
                comparison=request["promotion"]["comparison"],
                checks_passed=True,
                baseline=dict(ms=10),
                candidate=dict(ms=7),
            )
        if "seed_batch" in request:
            record.update(
                verdict="measured",
                evidence=dict(
                    seed_batch=request["seed_batch"],
                    measurements=[
                        dict(seed=i, value=1) for i in request["seed_batch"]["seeds"]
                    ],
                ),
            )
        if request["role"] == getattr(self, "overspent", None):
            record["input_tokens"] = 5
        if request["role"] != "grade":
            if key not in self.started:
                self.started.add(key)
                return "submitted", self.sent[key], None
            from arc_lab.controller.mcp import api

            token = request["mcp"]["token"]
            if hasattr(self, "verify_environment"):
                self.verify_environment(request, token)

            def call(name, /, **args):
                return api.call(self.db(), token, dict(name=name, arguments=args))

            if request["role"] == "mastermind":
                args = dict(
                    title="index",
                    body="try indexing",
                    request_id="queue",
                    **getattr(self, "assignment", {}),
                )
                if getattr(self, "skip_queue", False):
                    first = None
                else:
                    first = call("investigations.create", **args)
                    if "experiment" in args and hasattr(self, "first_experiment"):
                        assert first["status"] == "existing completed"
                        assert first["id"] == self.first_experiment
                    else:
                        assert first["status"] == "committed"
                        if "experiment" in args:
                            self.first_experiment = first["id"]
                    assert first == call("investigations.create", **args)
                    assert "error" in call(
                        "investigations.create", **dict(args, title="different")
                    )
            else:
                assert "error" in call(
                    "goals.review", body="stop", request_id="forbidden"
                )
                assert "error" in call(
                    "artifacts.cite_input", name="missing.bin", request_id="missing"
                )
                assert "status" in call(
                    "artifacts.cite_input", name="sample.bin", request_id="citation"
                )
                outputs = {
                    "sample.bin": base64.b64encode(b"unique-output-marker").decode()
                }
                outputs.update(getattr(self, "extra_outputs", {}))
                for _ in range(2):
                    assert api.call(self.db(), token, dict(outputs=outputs)) == {
                        "stored": len(outputs)
                    }
        if hasattr(self, "adaptive"):
            self.adaptive(request, record, call if request["role"] != "grade" else None)
        if request["role"] == "mastermind":
            record["attachments"] = {
                "sample.bin": base64.b64encode(bytes(range(256))).decode()
            }
        with (
            tempfile.TemporaryDirectory() as d,
            patch.object(mounted, "OUTPUT", Path(d)),
        ):
            receipt = mounted.write(key, record)
            self.results[key] = (Path(d) / "result").read_bytes()
        return "completed", self.sent[key], json.loads(receipt)

    def acknowledge(self, row):
        pass

    def collect(self, row):
        data = self.results[row["manifest"]]
        return data + b"!" if self.corrupt else data


class PodmanCluster(Cluster):
    """Keep simulated Job delivery, but collect actual mounted evaluator output."""

    def __init__(self, image):
        super().__init__()
        self.inputs = {}
        self.headers = {}
        info = json.loads(
            subprocess.check_output(["podman", "image", "inspect", image])
        )[0]
        self.image_id = info["Id"]
        self.reference = "registry.lab/arc/evaluator@" + info["Digest"]

    def prepare(self, row, raw, files):
        if row["role"] == "grade":
            self.inputs[row["manifest"]] = (
                transfer.packet(raw, files),
                str(row["workspace"]),
            )
        return super().prepare(row, raw, files)

    def observe(self, body, original):
        key = body["metadata"]["annotations"]["arc.io/spec"]
        if key not in self.inputs:
            return super().observe(body, original)
        assert original in (None, self.sent[key])
        container = body["spec"]["template"]["spec"]["containers"][0]
        assert container["image"] == self.reference
        assert container["args"] == ["mounted-v1", key]
        if key not in self.headers:
            self.run_grade(key, container["args"])
        return "completed", self.sent[key], self.headers[key]

    def run_grade(self, key, args):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            inputs, outputs, log = root / "input", root / "output", root / "termination"
            inputs.mkdir()
            with patch.object(transfer, "ROOT", inputs):
                transfer.prepare(*self.inputs[key], key)
            # The unprivileged image user only writes inside this private directory.
            outputs.mkdir()
            outputs.chmod(0o777)
            log.touch()
            log.chmod(0o666)
            subprocess.run(
                [
                    "podman",
                    "run",
                    "--rm",
                    "--pull=never",
                    "--network=none",
                    "--read-only",
                    "--cap-drop=ALL",
                    "--security-opt=no-new-privileges",
                    "--memory=128m",
                    "--pids-limit=16",
                    "--user=65532:65532",
                    "-v",
                    f"{inputs}:/input:ro,Z",
                    "-v",
                    f"{outputs}:/output:Z",
                    "-v",
                    f"{log}:/dev/termination-log:Z",
                    self.image_id,
                    *args,
                ],
                check=True,
                timeout=30,
            )
            self.results[key] = ws.collect(outputs, {"result": mounted.MAX_OUTPUT})[
                "result"
            ]
            self.headers[key] = json.loads(log.read_bytes())


@unittest.skipUnless(
    os.getenv("ARC_TEST_POSTGRES") == "1", "disposable PostgreSQL required"
)
class Mounted(unittest.TestCase):
    connection = live.Research.connection
    change = live.Research.change
    work = live.Research.work

    def setUp(self):
        self.mounted_jobs = True
        live.Research.setUp(self)
        # Advance simulated transport retries without sleeping after a lost Job response.
        self.enterContext(patch("arc_lab.controller.incidents.delay", return_value=0))
        self.p["transport"] = "mounted-v1"
        os.environ["TEST_GRANTS"] = json.dumps({"demo": self.p})
        self.change("pause", revision=2)
        self.change("approve", revision=3)
        self.runtime = self.jobs.live.agent = self.jobs.live.evaluator = Cluster()
        self.runtime.db = lambda: self.db
        from arc_lab.controller.mcp import api

        certs = self.enterContext(tempfile.TemporaryDirectory())
        (Path(certs) / "ca.crt").write_text("synthetic")
        self.enterContext(patch.object(api, "CERTS", Path(certs)))
        self.enterContext(patch.dict(os.environ, ARC_MCP_HOST="offline.invalid"))

    def personal_recovery(self):
        self.change("pause",revision=4)
        opened = self.jobs.live.repository
        self.jobs.live.repository = lambda name,repo,project: opened(name,repo)
        self.enterContext(patch.dict(os.environ, ARC_CHECKS_IMAGE=self.p["evaluator"],
            TEST_GRANTS="{}", ARC_GIT_STACK="u"+"a"*19,
            ARC_UPSTREAM="x"*32,ARC_GIT_CA="ca",ARC_GIT_PROJECTS="{}"))
        self.enterContext(patch("arc_lab.controller.resources.check_quota", return_value={}))
        self.enterContext(patch("arc_lab.controller.retention.sweep_one"))
        self.db.execute("""UPDATE arc_campaign SET github_project=jsonb_build_object(
            'repository',repository,'owner','9','id','77','installation','4','head',%s::text),
            package=%s,budget=32000""",(self.tip,self.tip))
        self.change("configure",revision=5,model="demo",
                    checks=[dict(path="lookup.txt",test="contains",value="indexed")])
        self.change("approve",revision=6)
        return opened

    def test_repository_read_rechecks_grant_after_unlocked_io(self):
        from arc_lab.controller import repository_tools
        from arc_lab.controller.mcp import api

        other = self.connection()
        other.execute("SET lock_timeout='250ms'")
        verified = []

        def verify(request, token):
            if verified:
                return

            def invalidate(turn, name, args):
                # Commit cancellation while the worker is waiting on Git.
                with other.transaction():
                    other.execute("SELECT * FROM arc_campaign FOR NO KEY UPDATE")
                    other.execute(
                        "UPDATE arc_work SET cancel_reason='paused' WHERE operation=%s",
                        (turn["operation"],),
                    )
                return {"files": ["stale"]}

            with patch.object(repository_tools, "research_read", invalidate):
                try:
                    result = api.call(
                        self.db, token, dict(name="repository.list", arguments={})
                    )
                    self.assertEqual(result, {"error": "turn inactive"})
                finally:
                    other.execute("UPDATE arc_work SET cancel_reason=NULL")
            verified.append(True)

        self.runtime.verify_environment = verify
        for _ in range(20):
            self.leader.tick()
            if verified:
                break
        self.assertTrue(verified)

    def test_scoped_environment_delivery(self):
        from arc_lab.controller import agent_env
        from arc_lab.controller.mcp import api
        self.enterContext(patch.dict(os.environ, ARC_ROUTED="1", ARC_ENV_KEY_V1="10"*32,
                                     ARC_EGRESS_KEY="20"*32))
        self.change("pause", revision=4)
        value = "synthetic-value-1337"
        row, = agent_env.command(self.db,dict(action="create",name="WEATHER_API_KEY",
                                             value=value))["secrets"]
        self.control.change(self.db, dict(action="configure", name="demo", revision=5,
            model="demo", objective="test", request=uid(), hosts=["api.example.com"],
            environment=[dict(id=row["id"],version=1)]), "fixture")
        self.change("approve", revision=6)
        roles = set()
        def verify(request, token):
            self.assertNotIn(value, json.dumps(request))
            self.assertTrue(request["mcp"]["environment"])
            reply = api.call(self.db,token,dict(ready=True,environment=True))
            self.assertEqual(reply["environment"]["WEATHER_API_KEY"],value)
            self.assertEqual(reply["hosts"],["api.example.com"])
            self.assertIn("error",api.call(self.db,token,dict(name="test",arguments={"text":value})))
            roles.add(request["role"])
        self.runtime.verify_environment = verify
        for _ in range(80):
            self.leader.tick()
            self.db.execute("UPDATE arc_work SET retry_at=NULL")
            if len(roles)==2:
                break
        self.assertEqual(roles,{"mastermind","worker"})
        self.assertNotIn(value,str(self.db.execute("SELECT changes FROM arc_audit").fetchall()))

    def test_disconnect_drains_only_original_turn(self):
        from arc_lab.controller import incidents
        self.personal_recovery()
        for _ in range(14):
            self.leader.tick()
            if self.runtime.sent:
                break
        self.assertEqual(len(self.runtime.sent),1)
        self.db.execute("UPDATE arc_work SET retry_at=NULL")
        for _ in range(10):
            incidents.watch(self.leader,"disconnected")
            incidents.drain_effects(self.leader)
        self.assertEqual(len(self.runtime.sent),1)
        self.assertEqual(self.control.campaigns(self.db)[0]["spent"],3)
        self.assertEqual(self.db.execute("SELECT count(*) n FROM arc_usage").fetchone()["n"],1)

    def test_metered_failure_exhausts_budget(self):
        self.personal_recovery()
        self.db.execute("UPDATE arc_campaign SET spent=budget-3")
        def fail(req,record,call):
            record.update(state="failed")
            record.pop("value",None)
        self.runtime.adaptive=fail
        for _ in range(16):
            self.db.execute("UPDATE arc_work SET retry_at=NULL")
            self.leader.tick()
        row=self.control.campaigns(self.db)[0]
        self.assertEqual(row["spent"],32000)
        self.assertEqual(row["recovery"]["state"],"paused")
        self.assertEqual(row["recovery"]["incidents"][0]["cause"],"budget")
        self.assertFalse(row["blockers"])
        self.change("budget",revision=row["revision"],budget=50000)
        self.leader.tick()
        self.assertEqual(len(self.runtime.sent),1)
        self.assertEqual(self.control.campaigns(self.db)[0]["run_intent"],"paused")

    def test_access_outage_before_dispatch(self):
        from arc_lab.controller import control, repository
        from subprocess import CalledProcessError
        self.personal_recovery()
        for _ in range(12):
            self.leader.tick()
            if self.db.execute("SELECT 1 FROM arc_workspace WHERE state='sealed'").fetchone():
                break
        with patch("arc_lab.controller.incidents.delay", return_value=60), patch.object(repository.Repository,"heads",side_effect=CalledProcessError(128,["git","ls-remote"])):
            self.leader.tick()
        self.assertFalse(self.runtime.sent)
        row=self.control.campaigns(self.db)[0]
        self.assertEqual(row["recovery"]["incidents"][0]["cause"],"github")
        self.assertIsNotNone(self.work()["retry_at"])
        self.leader=control.Coordinator(self.db,"replacement",self.jobs)
        self.leader.tick()
        self.assertFalse(self.runtime.sent)
        self.db.execute("UPDATE arc_work SET retry_at=NULL")
        self.leader.tick()
        self.assertEqual(len(self.runtime.sent),1)
        # A lost POST response must not need fresh Git access to observe the Job.
        with patch.object(repository.Repository,"heads",side_effect=AssertionError):
            self.db.execute("UPDATE arc_work SET retry_at=NULL")
            self.leader.tick()
        self.assertEqual(len(self.runtime.sent),1)
        self.assertFalse(self.control.campaigns(self.db)[0]["recovery"]["incidents"])

    def test_planning_lights_latest_research(self):
        from arc_lab.controller import graph, topology
        key = graph.node(self.db, "demo", "question", "question", "body", author="operator")
        self.db.execute("UPDATE arc_campaign SET spent=budget-1")
        self.assertIsNotNone(self.leader.reserve())
        self.assertEqual(self.work()["reserved_tokens"], 1)
        data = topology.snapshot(self.db, "demo")
        self.assertEqual(data["roles"], ["planning"])
        self.assertEqual([n["id"] for n in data["nodes"] if n["active"]], [key])

    def test_recheck_sealed_hold(self):
        self.personal_recovery()
        for _ in range(12):
            self.leader.tick()
            if self.db.execute("SELECT 1 FROM arc_workspace WHERE state='sealed'").fetchone():
                break
        self.assertFalse(self.runtime.sent)
        self.assertEqual(self.work()["reserved_tokens"], 16000)
        with self.db.transaction(force_rollback=True):
            self.db.execute("UPDATE arc_campaign SET spent=budget")
            self.leader.tick()
            self.assertFalse(self.runtime.sent)
            self.assertEqual(self.work()["reserved_tokens"], 0)
            self.assertFalse(self.control.campaigns(self.db)[0]["blockers"])
        self.db.execute("UPDATE arc_campaign SET spent=budget-1")
        self.leader.tick()
        self.assertEqual(self.work()["reserved_tokens"], 1)
        self.assertEqual(len(self.runtime.sent), 1)

    def test_pause_prepared_operation(self):
        self.personal_recovery()
        for _ in range(12):
            self.leader.tick()
            if self.db.execute("SELECT 1 FROM arc_workspace WHERE state='sealed'").fetchone():
                break
        self.assertTrue(self.db.execute("SELECT 1 FROM arc_workspace WHERE state='sealed'").fetchone())
        self.change("pause",revision=7)
        from arc_lab.controller import control
        self.leader=control.Coordinator(self.db,"new",self.jobs)
        self.leader.tick()
        self.assertEqual(self.work()["state"],"failed")
        self.assertFalse(self.runtime.sent)
        self.assertEqual(self.control.campaigns(self.db)[0]["recovery"]["state"],"paused")
        self.assertFalse(self.control.campaigns(self.db)[0]["blockers"])

    def test_missing_receipt_held_after_restart(self):
        self.personal_recovery()
        from arc_lab.controller import control
        self.runtime.observe=lambda body,uid: ("unknown",uid,None)
        for index in range(22):
            self.db.execute("UPDATE arc_work SET retry_at=NULL")
            if index==7:
                self.leader=control.Coordinator(self.db,"new",self.jobs)
            self.leader.tick()
        self.assertEqual(len(self.runtime.sent),1)
        self.assertEqual(self.work()["state"],"unknown")
        self.assertGreater(self.work()["reserved_tokens"], 0)
        row=self.control.campaigns(self.db)[0]
        self.assertEqual(row["unknowns"],1)
        self.assertEqual(row["recovery"]["state"],"needs attention")
        self.assertEqual(row["recovery"]["incidents"][0]["cause"],"usage")
        self.leader.tick()
        self.assertEqual(self.control.campaigns(self.db)[0]["recovery"]["state"], "needs attention")
        self.assertEqual(len(self.runtime.sent), 1)

    def test_personal_automatic_publication(self):
        self.recover_publication(False)

    def test_independent_disconnected_publication(self):
        self.recover_publication(True)

    def recover_publication(self, independent):
        """Run both roles, lose a Job response, fail one grade, then lose the push reply."""
        from arc_lab.controller import checks
        from provisioner.publication import Approval, publish_accepted
        from provisioner.github import Repository as Target

        opened = self.personal_recovery()
        if independent:
            self.runtime.assignment = dict(expected_output="implementation")

        def publish(c, intent):
            a = Approval(
                "uid",
                Target(9, 4, 77, c["repository"]),
                "demo",
                intent["operation"],
                intent["stamp"],
                ("**",),
                intent["base"],
                intent["commit"],
                intent["main"],
            )
            with opened("demo", c["repository"]) as repo:
                self.assertEqual(
                    publish_accepted(repo, a, intent["changes"], lambda: a), a.commit
                )
            raise OSError("lost publication response")

        def verify(req, record, call):
            if req["role"] == "grade":
                record.update(checks.grade(req))

        self.runtime.adaptive = verify
        observe = self.runtime.observe

        def fail_once(body, original):
            key = body["metadata"]["annotations"]["arc.io/spec"]
            req = self.runtime.requests[key]
            if req["role"] == "grade" and "grade_retry" not in req:
                return "grade_failed", self.runtime.sent[key], None
            return observe(body, original)

        self.runtime.observe = fail_once
        with patch(
            "arc_lab.controller.live.publish_accepted", side_effect=publish
        ) as sent:
            for index in range(48):
                if index == 8:
                    from arc_lab.controller import control

                    self.leader = control.Coordinator(self.db, "replacement", self.jobs)
                self.db.execute("UPDATE arc_work SET retry_at=NULL")
                if independent and sent.called:
                    from arc_lab.controller import incidents

                    incidents.drain_effects(self.leader)
                else:
                    self.leader.tick()
            if independent:
                sent.assert_called_once()
                self.assertEqual(len(self.runtime.sent), 4)
                self.assertEqual(
                    self.db.execute(
                        "SELECT count(*) AS n FROM arc_node WHERE kind='acceptance'"
                    ).fetchone()["n"],
                    1,
                )
                self.assertEqual(
                    self.db.execute(
                        "SELECT state FROM arc_work WHERE spec ? 'planner'"
                    ).fetchone()["state"],
                    "finished",
                )
                return
            self.assertEqual(
                self.work()["state"], "finished", str(self.control.campaigns(self.db))
            )
            sent.assert_called_once()
            self.assertFalse(
                self.db.execute(
                    "SELECT 1 FROM arc_incident WHERE resolved IS NULL AND operation IS NOT NULL"
                ).fetchone()
            )
            self.assertTrue(
                self.db.execute(
                    "SELECT 1 FROM arc_incident WHERE resolved IS NOT NULL AND cause='transport'"
                ).fetchone()
            )
        self.assertEqual(len(self.runtime.sent), 5)
        self.assertEqual(
            sum(req["role"] == "mastermind" for req in self.runtime.requests.values()),
            2,
        )
        self.assertEqual(self.git("rev-parse", "main"), self.tip)
        self.assertEqual(self.git("show", "arc/research:lookup.txt"), "indexed")
        self.assertEqual(self.control.campaigns(self.db)[0]["spent"], 9)

    def test_parallel_cancellation(self):
        """Drain a running worker after two early findings and a leader restart."""
        from arc_lab.controller import control
        from arc_lab.controller.mcp import api

        self.enterContext(patch.dict(os.environ, ARC_SUBSCRIPTION_SLOTS="2"))
        self.p["budget"] = 60
        os.environ["TEST_GRANTS"] = json.dumps({"demo": self.p})
        self.change("pause", revision=4)
        self.change("budget", revision=5, budget=60)
        self.change("approve", revision=6)
        self.runtime.lost = False
        self.runtime.skip_queue = True
        plans = []

        def act(request, record, call):
            if request["role"] == "mastermind":
                plans.append(request["operation"])
                if len(plans) == 1:
                    self.assertIn(
                        "id",
                        call(
                            "investigations.create",
                            request_id="report",
                            title="audit",
                            body="audit",
                            priority=100,
                            expected_output="report",
                            wake_policy=dict(early_escalations=["execution_blocked"]),
                        ),
                    )
                else:
                    for item in call("investigations.list")["items"]:
                        if item["status"] == "active":
                            result = call(
                                "investigations.cancel",
                                request_id="stop",
                                id=item["id"],
                                expected_revision=item["revision"],
                                reason="covered",
                            )
                            self.assertEqual(result["status"], "draining")
                    call(
                        "goals.review",
                        revision=1,
                        outcome="retain",
                        disposition="needs_direction",
                        reason="No further comparisons",
                        question="Which dataset next?",
                        options="Supply a holdout or a new workload",
                        request_id="done",
                    )
            elif request["role"] == "worker":
                plan = request["packet"]["plan"]
                if plan["title"] == "audit":
                    for i, expected in enumerate(("requested", "already requested")):
                        result = call(
                            "research.record_finding",
                            request_id=str(i),
                            title="Missing input",
                            body="Cannot read",
                            escalation=dict(
                                category="execution_blocked",
                                reason="needed",
                                affects=[plan["id"]],
                            ),
                        )
                        self.assertEqual(result["attention"], expected)

        observed = self.runtime.observe
        held = {}

        def hold(body, uid):
            key = body["metadata"]["annotations"]["arc.io/spec"]
            req = self.runtime.requests[key]
            if req["role"] == "worker" and req["packet"]["plan"]["title"] == "audit":
                if key not in held:
                    outcome = observed(body, uid)
                    if outcome[0] == "completed":
                        held[key] = outcome
                return "submitted", self.runtime.sent[key], None
            return observed(body, uid)

        self.runtime.observe = hold
        self.runtime.adaptive = act
        for _ in range(35):
            self.leader.tick()
            if held:
                break
        self.assertTrue(held)
        self.leader = control.Coordinator(self.db, "restart", self.jobs)
        for _ in range(28):
            self.leader.tick()
        self.assertEqual(len(plans), 2)
        row = self.db.execute(
            "SELECT * FROM arc_work WHERE cancel_reason IS NOT NULL"
        ).fetchone()
        self.assertEqual(row["reserved_tokens"], 5)
        token = self.runtime.requests[next(iter(held))]["mcp"]["token"]
        self.assertIn(
            "error",
            api.call(
                self.db,
                token,
                dict(
                    name="research.record_finding",
                    arguments=dict(title="late", body="late", request_id="late"),
                ),
            ),
        )
        def release(body, uid):
            key = body["metadata"]["annotations"]["arc.io/spec"]
            return held[key] if key in held else observed(body, uid)

        self.runtime.observe = release
        for _ in range(20):
            self.leader.tick()
        # A review during draining cannot declare exhaustion. Reassess once
        # after the final receipt and wait without buying more turns.
        self.assertEqual(len(plans), 3)
        self.assertIsNotNone(
            self.db.execute("SELECT waiting FROM arc_agenda").fetchone()["waiting"]
        )
        self.assertEqual(
            self.db.execute(
                "SELECT status FROM arc_frontier WHERE cancellation IS NOT NULL"
            ).fetchone()["status"],
            "exhausted",
        )
        self.assertIsNone(
            self.db.execute(
                "SELECT 1 FROM arc_review WHERE operation=%s", (row["operation"],)
            ).fetchone()
        )
        campaign = self.db.execute("SELECT * FROM arc_campaign").fetchone()
        self.assertEqual(campaign["desired"], "running")
        turn = self.db.execute(
            "SELECT * FROM arc_turn WHERE operation=%s AND role='worker'",
            (row["operation"],),
        ).fetchone()
        self.jobs.live.settle(
            self.db, row, campaign, "worker", turn["job_uid"], turn["receipt"]
        )
        self.assertEqual(
            self.db.execute("SELECT spent FROM arc_campaign").fetchone()["spent"],
            self.db.execute("SELECT sum(tokens) AS n FROM arc_usage").fetchone()["n"],
        )

    def test_one_slot_batch(self):
        self.compare_slots(1)

    def test_two_slot_batch(self):
        self.compare_slots(2)

    def test_two_slot_batch_with_chat(self):
        self.compare_slots(2, with_chat=True)

    def answer_during_batch(self):
        from arc_lab.controller import chat, chat_events, chat_runtime
        from test_campaign_chat import answer

        query = dict(verb="send", campaign="demo", kind="question",
                     body="Which evidence is ready?", request=uid())
        turns = self.db.execute("SELECT * FROM arc_turn ORDER BY operation,role").fetchall()
        with patch.dict(os.environ, ARC_ROUTED="1", ARC_GIT_STACK="owner"), patch.object(
            chat_events, "connect", self.connection
        ):
            chat.command(self.db, query)
            self.assertEqual(str(chat_runtime.claim(self.db)["request"]), query["request"])
            receipt = answer("Both investigations are in progress.")
            for _ in range(2):
                chat_runtime.finish(self.db, query["request"], receipt)
        self.assertEqual(self.db.execute("SELECT state,tokens FROM arc_message").fetchall(),
                         [dict(state="answered", tokens=3)])
        self.assertEqual(self.db.execute("SELECT * FROM arc_turn ORDER BY operation,role").fetchall(), turns)

    def compare_slots(self, slots, with_chat=False):
        """Same budget and evaluator. Hold a report while a separate patch is ready."""
        self.enterContext(patch.dict(os.environ, ARC_SUBSCRIPTION_SLOTS="2"))
        self.p["budget"] = 90
        os.environ["TEST_GRANTS"] = json.dumps({"demo": self.p})
        self.change("pause", revision=4)
        self.change("budget", revision=5, budget=90)
        self.change("configure", revision=6, model="demo", concurrency=slots)
        self.change("approve", revision=7)
        self.runtime.lost = False
        self.runtime.assignment = dict(
            expected_output="report", priority=10, wake_policy=dict(batch="matched")
        )
        observe = self.runtime.observe
        starts = {}
        plans = []

        def hold(body, uid):
            key = body["metadata"]["annotations"]["arc.io/spec"]
            req = self.runtime.requests[key]
            if req["role"] == "worker":
                name = req["packet"]["plan"]["title"]
                starts.setdefault(name, tick)
                if name == "index" and tick < 35:
                    return "submitted", self.runtime.sent[key], None
            return observe(body, uid)

        def act(request, record, call):
            if request["role"] == "mastermind":
                plans.append(tick)
                if len(plans) == 1:
                    args = dict(
                        title="patch",
                        body="apply index",
                        expected_output="implementation",
                        wake_policy=dict(batch="matched"),
                    )
                    results = [
                        call("investigations.create", request_id=str(i), **args)
                        for i in range(2)
                    ]
                    self.assertEqual(results[0]["id"], results[1]["id"])
                else:
                    call(
                        "goals.review",
                        revision=1,
                        outcome="retain",
                        disposition="needs_direction",
                        reason="No further comparisons",
                        question="Which dataset next?",
                        options="Supply a holdout or a new workload",
                        request_id="done",
                    )
            elif (
                request["role"] == "worker"
                and request["packet"]["plan"]["title"] == "index"
            ):
                record["value"] = dict(
                    report="inputs ordered", changes={"lookup.txt": "incidental"}
                )
                call(
                    "research.record_finding",
                    title="order",
                    body="inputs ordered",
                    request_id="finding",
                )

        self.runtime.observe = hold
        self.runtime.adaptive = act
        accepted = None
        peak = 0
        answered = False
        for tick in range(75):
            self.leader.tick()
            peak = max(
                peak,
                self.db.execute(
                    "SELECT count(*) AS n FROM arc_turn WHERE role='worker' AND state='submitted'"
                ).fetchone()["n"],
            )
            if with_chat and peak == slots and not answered:
                self.answer_during_batch()
                answered = True
            if (
                accepted is None
                and self.db.execute(
                    "SELECT 1 FROM arc_node WHERE kind='acceptance'"
                ).fetchone()
            ):
                accepted = tick
        self.assertEqual(answered, with_chat)
        self.assertIsNotNone(accepted)
        self.assertEqual(accepted < 35, slots == 2)
        self.assertEqual(peak, slots)
        self.assertEqual(len(plans), 2)
        self.assertGreater(plans[-1], 34)
        self.assertEqual(
            self.db.execute("SELECT spent,chat_reserved FROM arc_campaign").fetchone(),
            dict(spent=15 if with_chat else 12, chat_reserved=0),
        )
        self.assertEqual(
            self.db.execute(
                "SELECT count(DISTINCT workspace) AS n FROM arc_workspace WHERE role='worker'"
            ).fetchone()["n"],
            2,
        )
        self.assertEqual(
            self.db.execute(
                "SELECT count(*) AS n FROM arc_node WHERE kind='finding'"
            ).fetchone()["n"],
            1,
        )
        self.assertEqual(
            self.db.execute("SELECT count(*) AS n FROM arc_review").fetchone()["n"], 1
        )
        self.assertEqual(
            self.db.execute("SELECT count(*) AS n FROM arc_frontier").fetchone()["n"], 2
        )
        return starts, accepted, plans

    def test_parallel_research(self):
        self.parallel(False)

    def test_integrate_stale_patch(self):
        self.parallel(True)

    def parallel(self, integrate):
        """Hold A while B reports. A second decision launches C before A returns."""
        self.enterContext(patch.dict(os.environ, ARC_SUBSCRIPTION_SLOTS="2"))
        self.p["budget"] = 90
        os.environ["TEST_GRANTS"] = json.dumps({"demo": self.p})
        self.change("pause", revision=4)
        self.change("budget", revision=5, budget=90)
        self.change("approve", revision=6)
        self.runtime.lost = False
        original = self.runtime.observe
        calls = []
        release = False

        def hold(body, uid):
            key = body["metadata"]["annotations"]["arc.io/spec"]
            req = self.runtime.requests[key]
            if (
                req["role"] == "worker"
                and req["packet"]["plan"]["title"] == "index"
                and not release
            ):
                return "submitted", self.runtime.sent[key], None
            return original(body, uid)

        def act(request, record, call):
            role = request["role"]
            if role == "mastermind":
                calls.append("plan")
                if calls.count("plan") == 1:
                    result = call(
                        "investigations.create",
                        title="inspect",
                        body="Sort order",
                        expected_output="report",
                        targets=["lookup.txt"],
                        request_id="B",
                    )
                    self.assertIn("id", result)
                    self.assertTrue(
                        call(
                            "investigations.check_overlap",
                            title="inspect",
                            targets=["lookup.txt"],
                        )["matches"]
                    )
                elif calls.count("plan") == 2:
                    listing = call("investigations.list")
                    self.assertTrue(
                        any(
                            i["title"] == "index" and i["status"] == "active"
                            for i in listing["items"]
                        )
                    )
                    self.assertTrue(
                        any(
                            i["title"] == "inspect" and i["status"] == "completed"
                            for i in listing["items"]
                        )
                    )
                    self.assertEqual(call("campaign.capacity")["reserved"], 10)
                    self.assertEqual(len(call("agents.list")["agents"]), 2)
                    self.assertIn(
                        "id",
                        call(
                            "investigations.create",
                            title="simplify",
                            body="Apply B",
                            expected_output="implementation",
                            request_id="C",
                        ),
                    )
                elif integrate and "index" not in calls:
                    # C has advanced the branch. Stay idle until A reports.
                    return
                elif integrate and "integrate" not in calls:
                    self.assertEqual(
                        self.db.execute(
                            "SELECT count(*) AS n FROM arc_node WHERE kind='acceptance'"
                        ).fetchone()["n"],
                        1,
                    )
                    listing = call("investigations.list")["items"]
                    sources = []
                    for item in listing:
                        if item["title"] in ("index", "simplify"):
                            ids = [
                                k
                                for k in item["evidence"]
                                if call("research.get_node", node=k)["node"]["kind"]
                                == "implementation"
                            ]
                            self.assertEqual(len(ids), 1)
                            sources += ids
                    self.assertEqual(len(sources), 2)
                    self.assertIn(
                        "id",
                        call(
                            "investigations.create",
                            title="integrate",
                            body="Apply A on top of C",
                            expected_output="integration",
                            combine=sources,
                            request_id="D",
                        ),
                    )
                else:
                    call(
                        "goals.review",
                        revision=1,
                        outcome="retain",
                        disposition="needs_direction",
                        reason="No further comparisons",
                        question="Which dataset next?",
                        options="Supply a holdout or a new workload",
                        request_id="done",
                    )
            elif role == "worker":
                title = request["packet"]["plan"]["title"]
                calls.append(title)
                if title == "index":
                    record["value"]["changes"] = {"lookup.txt": "fast\n"}
                elif title == "integrate":
                    plan = request["packet"]["plan"]
                    current = request["packet"]["snapshot"]
                    self.assertEqual(current["files"]["lookup.txt"], "indexed\n")
                    self.assertNotEqual(current["base"], self.tip)
                    patches = [
                        call("research.get_implementation", node=k, path="lookup.txt")[
                            "text"
                        ]
                        for k in plan["metadata"]["combine"]
                    ]
                    self.assertCountEqual(patches, ["fast\n", "indexed\n"])
                    record["value"]["changes"] = {"lookup.txt": "fast indexed\n"}
                elif title == "inspect":
                    self.assertIn("error", call("campaign.capacity"))
                    record["value"] = dict(report="inputs already sorted", changes={})

        self.runtime.observe = hold
        self.runtime.adaptive = act

        def tick(n):
            for _ in range(n):
                self.leader.tick()

        tick(45)
        self.assertEqual(
            calls[:4],
            ["plan", "inspect", "plan", "simplify"],
            str(
                self.db.execute(
                    "SELECT state,lane,spec->>'planner' parent FROM arc_work"
                ).fetchall()
            ),
        )
        self.assertNotIn("index", calls)
        release = True
        tick(55)
        self.assertEqual(calls.count("index"), 1)
        if integrate:
            self.assertEqual(calls.count("integrate"), 1)
            self.assertEqual(
                self.git("show", "arc/research:lookup.txt"), "fast indexed"
            )
        self.assertEqual(
            self.db.execute("SELECT count(*) AS n FROM arc_review").fetchone()["n"],
            3 if integrate else 2,
        )
        self.assertEqual(
            self.db.execute(
                "SELECT count(*) AS n FROM arc_node WHERE kind='acceptance'"
            ).fetchone()["n"],
            2 if integrate else 1,
        )
        self.assertEqual(
            self.db.execute(
                "SELECT count(*) AS n FROM arc_node WHERE kind='evaluation' AND metadata->>'stale'='true'"
            ).fetchone()["n"],
            1,
        )

    def test_concurrent_subscription_slots(self):
        from arc_lab.controller import capacity, control

        self.enterContext(patch.dict(os.environ, ARC_SUBSCRIPTION_SLOTS="2"))
        other = dict(self.p, repository="owner/other")
        os.environ["TEST_GRANTS"] = json.dumps({"demo": self.p, "other": other})
        self.change("create", name="other", mode="subscription", package="a" * 40, model="demo")
        self.change("approve", name="other", revision=1)
        self.runtime.lost = False
        observe = self.runtime.observe
        with patch.object(self.runtime, "observe", side_effect=lambda body, uid: ("submitted", uid, None)):
            for _ in range(12):
                self.leader.tick()
        turns = self.db.execute("SELECT slot,state FROM arc_turn ORDER BY slot").fetchall()
        self.assertEqual(turns, [dict(slot=s, state="submitted") for s in ("subscription", "subscription:2")])
        self.assertEqual(sorted(r.get("session_slot",1) for r in self.runtime.requests.values()), [1,2])
        self.assertEqual(capacity.fleet(self.db)["token_reservation"], 8)
        policy = self.work()["spec"]["live"]
        self.assertIsNone(capacity.subscription_slot(self.db, policy))
        self.assertEqual(self.db.execute("SELECT count(*) n FROM arc_invocation").fetchone()["n"], 2)
        self.leader = control.Coordinator(self.db, "B", self.jobs)
        def hold_primary(body, uid):
            key = body["metadata"]["annotations"]["arc.io/spec"]
            if not self.runtime.requests[key].get("session_slot"):
                return "submitted", uid, None
            return observe(body, uid)
        with patch.object(self.runtime, "observe", side_effect=hold_primary):
            for _ in range(10):
                self.leader.tick()
                if capacity.fleet(self.db)["agents"] == 1:
                    break
        self.assertEqual(len(self.runtime.sent), 2)
        self.assertEqual(self.db.execute("SELECT count(*) n FROM arc_usage").fetchone()["n"], 1)
        self.assertEqual(self.db.execute("SELECT state FROM arc_turn WHERE slot='subscription:2'").fetchone()["state"],"finished")
        self.assertEqual(
            capacity.fleet(self.db)["token_reservation"], 8
        )  # worker reserved before dispatch
        self.assertEqual(capacity.subscription_slot(self.db, policy), "subscription:2")
        self.assertIsNone(capacity.subscription_slot(self.db, dict(policy, image="old")))
        with patch.dict(os.environ, ARC_SUBSCRIPTION_SLOTS="1"):
            self.assertIsNone(capacity.subscription_slot(self.db, policy))
        self.db.execute("UPDATE arc_turn SET state='unknown' WHERE slot='subscription'")
        self.assertIsNone(capacity.subscription_slot(self.db, policy))
        self.assertEqual(capacity.profile(self.db)["status"], "unknown")

    def benchmark(self, stale=False, smoke=False):
        from argparse import Namespace
        from arc_lab.controller import enrollment, qualification, storage

        self.p["promotion_criteria"] = dict(min_gain=0.15)
        os.environ["TEST_GRANTS"] = json.dumps({"demo": self.p})
        os.environ["ARC_RELEASE"] = "test"
        self.change("pause", revision=4)
        self.change("approve", revision=5)
        self.runtime.lost = False
        for _ in range(30):
            self.leader.tick()
        self.assertEqual(self.work()["state"], "finished")
        tip = self.git("rev-parse", "arc/research")
        refs = dict(repository="owner/demo", main=self.tip, research=tip)
        with (
            patch.object(enrollment, "verify", return_value=refs),
            patch.object(enrollment, "open_repository", self.jobs.live.repository),
        ):
            check = enrollment.promotion_check(self.db, "demo")
            args = Namespace(
                name="demo",
                reason="review",
                revision=check["revision"],
                comparison="bad",
            )
            with self.assertRaises(ValueError):
                qualification.request(self.db, args)
            args.comparison = check["comparison"]
            work = qualification.request(self.db, args)
            self.assertEqual(work, qualification.request(self.db, args))
            self.runtime.lost = True
            self.runtime.smoke = smoke
            for _ in range(3):
                self.leader.tick()
            self.assertEqual(len(self.runtime.sent), 4)
            if stale:
                live.Research.move_main(self, "new baseline\n")
            self.db.close()
            self.db = self.connection()
            storage.migrate(self.db)
            self.leader = self.control.Coordinator(self.db, "new", self.jobs)
            for _ in range(6):
                self.leader.tick()
            done = qualification.request(self.db, args)
            self.assertEqual(done["state"], "finished")
            self.assertEqual(work["operation"], done["operation"])
            result = self.db.execute(
                "SELECT result FROM arc_review WHERE operation=%s", (done["operation"],)
            ).fetchone()["result"]
            self.assertEqual(result["qualified"], not (stale or smoke))
            self.assertEqual(len(self.runtime.sent), 4)
            self.assertEqual(self.git("rev-parse", "arc/research"), tip)
            self.assertEqual(self.git("branch", "--list", "arc/proposal-*"), "")
            c = self.control.campaigns(self.db)[0]
            self.assertEqual((c["desired"], c["spent"]), ("paused", 6))
            self.assertEqual(c["benchmark"]["qualified"], not (stale or smoke))
            after = enrollment.promotion_check(self.db, "demo")
            expected = (
                "blocked" if stale else "not_qualified" if smoke else "review_required"
            )
            self.assertEqual(after["stage"], expected)
            self.assertFalse(after["publishable"])
            if not stale and not smoke:
                self.draft(args, after)

    def draft(self, args, check):
        from arc_lab.controller import proposals

        args.receipt = check["benchmark_receipt"]
        records = []
        posts = []

        def github(query="", data=None):
            if not data:
                return records
            posts.append(data)
            repo = dict(full_name="owner/demo")
            records.append(
                dict(
                    number=42,
                    draft=data["draft"],
                    state="open",
                    body=data["body"],
                    base=dict(repo=repo, ref=data["base"], sha=self.tip),
                    head=dict(repo=repo, ref=data["head"], sha=check["research"]),
                )
            )
            raise OSError("response lost")

        with (
            patch.dict(os.environ, ARC_ORIGIN="https://arc.invalid"),
            patch.object(proposals, "Pulls") as api,
        ):
            api.return_value.call.side_effect = github
            with self.assertRaises(OSError):
                proposals.publish(self.db, args)
            saved = records.pop()
            with self.assertRaises(ValueError):
                proposals.publish(self.db, args)
            records.append(saved)
            for _ in range(2):
                self.assertEqual(
                    proposals.publish(self.db, args)["url"],
                    "https://github.com/owner/demo/pull/42",
                )
            saved["draft"] = False
            with self.assertRaises(ValueError):
                proposals.publish(self.db, args)
            self.assertEqual(len(posts), 1)
            self.assertEqual(self.git("rev-parse", "main"), self.tip)
            self.assertEqual(self.git("rev-parse", posts[0]["head"]), check["research"])

    def test_recover_benchmark(self):
        self.benchmark()

    def test_stale_benchmark(self):
        self.benchmark(stale=True)

    def test_smoke_only_benchmark(self):
        self.benchmark(smoke=True)

    def test_resume_seed_batches(self):
        from arc_lab.controller import capacity, storage

        self.change("pause", revision=4)
        self.p.update(
            resources=dict(gpu_count=1, deadline=240, vram_mib=512),
            seed_batches=[[7, 42], [97]],
        )
        self.jobs.live.gpu = self.runtime
        self.runtime.observation = ("complete", None)
        with (
            patch.dict(
                os.environ,
                TEST_GRANTS=json.dumps({"demo": self.p}),
                ARC_GRM_ENABLED="1",
            ),
            patch("arc_lab.controller.resources.check_quota", return_value={}),
        ):
            self.change("approve", revision=5)
            for _ in range(32):
                self.leader.tick()
                if self.db.execute(
                    "select 1 from arc_workspace where part=2"
                ).fetchone():
                    break
            self.assertTrue(
                self.db.execute("select 1 from arc_workspace where part=2").fetchone()
            )
            self.assertEqual(len(self.runtime.sent), 3)
            self.db.close()
            self.db = self.connection()
            storage.migrate(self.db)
            self.leader = self.control.Coordinator(self.db, "B", self.jobs)
            for _ in range(15):
                self.leader.tick()
            self.assertEqual(self.work()["state"], "finished")
            self.assertEqual(len(self.runtime.sent), 4)
            self.assertEqual(self.git("show", "arc/research:lookup.txt"), "linear")
            self.assertEqual(self.control.campaigns(self.db)[0]["spent"], 6)
            result = self.db.execute("select result from arc_review").fetchone()[
                "result"
            ]
            self.assertEqual(result["verdict"], "measured")
            parts = result["evidence"]["batches"]
            self.assertEqual(
                [part["evidence"]["seed_batch"]["seeds"] for part in parts],
                self.p["seed_batches"],
            )
            self.assertEqual(len({part["job_uid"] for part in parts}), 2)
            self.assertEqual({item["part"] for item in capacity.gpu(self.db)}, {1, 2})

    def gpu_run(self, terminal):
        from arc_lab.controller import capacity

        self.change("pause", revision=4)
        self.p["resources"] = dict(gpu_count=1, deadline=120, vram_mib=512)
        self.jobs.live.gpu = self.runtime
        self.runtime.lost = False
        original = self.runtime.observe
        phases = iter(["queued", "running", "draining", terminal])

        def observe(body, uid):
            if body["metadata"].get("namespace") != "gpu-batch":
                return original(body, uid)
            self.assertTrue(body["spec"]["suspend"])
            phase = next(phases, terminal)
            key = body["metadata"]["annotations"]["arc.io/spec"]
            self.assertEqual(uid, self.runtime.sent[key])
            self.runtime.observation = (
                phase,
                "DeadlineExceeded" if phase == "failed" else None,
            )
            if phase == "complete":
                return original(body, uid)
            return ("unknown" if phase == "failed" else "submitted"), uid, None

        self.runtime.observe = observe
        with (
            patch.dict(
                os.environ,
                TEST_GRANTS=json.dumps({"demo": self.p}),
                ARC_GRM_ENABLED="1",
            ),
            patch("arc_lab.controller.resources.check_quota", return_value={}),
        ):
            self.change("approve", revision=5)
            restarted = False
            for _ in range(40):
                self.leader.tick()
                if not restarted and capacity.gpu(self.db):
                    self.assertEqual(capacity.gpu(self.db)[0]["phase"], "queued")
                    self.db.close()
                    self.db = self.connection()
                    self.leader = self.control.Coordinator(
                        self.db, "replacement", self.jobs
                    )
                    restarted = True
            self.assertTrue(restarted)
            self.assertEqual(len(self.runtime.sent), 3)
            history = self.db.execute(
                "select phase,job_uid from arc_gpu_event order by observed"
            ).fetchall()
            self.assertEqual(
                [r["phase"] for r in history],
                ["queued", "running", "draining", terminal],
            )
            self.assertEqual(len({r["job_uid"] for r in history}), 1)
            self.assertEqual(self.control.campaigns(self.db)[0]["spent"], 6)
            return capacity.gpu(self.db)[0]

    def test_gpu_restart_while_queued(self):
        result = self.gpu_run("complete")
        self.assertEqual(self.work()["state"], "finished")
        self.assertEqual(result["receipt"], self.work()["evidence"])
        self.assertIsNotNone(result["wait_seconds"])

    def test_gpu_deadline_after_restart(self):
        result = self.gpu_run("failed")
        self.assertEqual(result["reason"], "DeadlineExceeded")
        self.assertIsNone(result["receipt"])
        self.assertEqual(self.git("show", "arc/research:lookup.txt"), "linear")

    def test_successor_and_durable_wait(self):
        self.successor(False)

    def test_personal_successor_and_durable_wait(self):
        self.successor(True)

    def test_upgraded_owner_successor(self):
        self.successor(False, imported=True)

    def test_upgraded_personal_successor(self):
        self.successor(True, imported=True)

    def successor(self, personal, imported=False):
        from arc_lab.controller import agenda, control, graph, incidents

        if personal:
            self.personal_recovery()
        else:
            self.change("pause", revision=4)
            self.p["budget"] = 100
            os.environ["TEST_GRANTS"] = json.dumps({"demo": self.p})
            self.change("budget", revision=5, budget=100)
            self.change("approve", revision=6)
        if imported:
            # Rebuild the projection from the existing, approved campaign before
            # dispatch. test_controller separately covers the old physical schema.
            with self.db.transaction():
                self.db.execute("DELETE FROM arc_goal WHERE campaign='demo'")
                self.db.execute("DELETE FROM arc_goal_event WHERE campaign='demo'")
                self.db.execute("DELETE FROM arc_agenda WHERE campaign='demo'")
                agenda.migrate(self.db)
                agenda.migrate(self.db)
            self.assertEqual(agenda.read(self.db, "demo")["legacy"], "mission")
            self.assertFalse(self.runtime.sent)
        self.runtime.skip_queue = True
        self.runtime.lost = False
        before = self.db.execute(
            "SELECT approved,approval_binding FROM arc_campaign"
        ).fetchone()
        seen = []

        def act(req, record, call):
            state = req["packet"]["agenda"]
            seen.append(state["focus"])
            if len(seen) == 1:
                # A control or an assignment is not evidence for a goal. The
                # director must be able to correct it within the same turn.
                control_id = self.db.execute(
                    "SELECT id FROM arc_node WHERE campaign='demo' AND kind='control' LIMIT 1"
                ).fetchone()["id"]
                invalid = call(
                    "goals.review", revision=state["revision"], outcome="retain",
                    disposition="await_result", evidence=[control_id],
                    reason="Waiting for work", request_id="next",
                )
                self.assertIn("evidence", invalid["error"])
                ref = call(
                    "research.record_finding",
                    title="Baseline",
                    body="Input case reproduced",
                    request_id="finding",
                )
                result = call(
                    "goals.review",
                    revision=state["revision"],
                    outcome="achieved",
                    evidence=[ref["id"]],
                    reason="Reproduced the input",
                    disposition="continue",
                    question="Do updates preserve order?",
                    criterion="Check adjacent keys",
                    decision="Choose when to sort",
                    novelty="Untested updates",
                    cost="one worker",
                    request_id="next",
                )
            else:
                result = call(
                    "goals.review",
                    revision=state["revision"],
                    outcome="retain",
                    reason="Missing input",
                    disposition="needs_direction",
                    question="Which updates matter?",
                    options=["Choose append", "Choose delete"],
                    request_id="wait",
                )
            self.assertIn("status", result)

        self.runtime.adaptive = act
        for _ in range(24):
            self.leader.tick()
        self.assertEqual(seen, [1, 2])
        self.assertEqual(
            agenda.read(self.db, "demo")["waiting"]["question"], "Which updates matter?"
        )
        self.assertEqual(
            agenda.read(self.db, "demo")["waiting"]["options"], "Choose append · Choose delete"
        )
        self.leader = control.Coordinator(self.db, "restarted", self.jobs)
        for _ in range(8):
            self.leader.tick()
            incidents.watch(self.leader, "connected")
        self.assertEqual(len(self.runtime.sent), 2)
        self.assertEqual(
            self.db.execute(
                "SELECT count(*) n FROM arc_incident WHERE cause='direction'"
            ).fetchone()["n"],
            1,
        )
        self.assertEqual(
            self.db.execute(
                "SELECT approved,approval_binding FROM arc_campaign"
            ).fetchone(),
            before,
        )
        graph.command(
            self.db,
            dict(
                campaign="demo",
                action="guidance",
                request=uid(),
                title="Focus",
                body="Study appends",
            ),
            "test",
        )
        for _ in range(10):
            self.leader.tick()
        self.assertEqual(seen, [1, 2, 2])

    def test_finished_planner_over_estimate(self):
        self.check_conclusion(300000)

    def test_finished_planner_over_budget(self):
        self.check_conclusion(100000)

    def check_conclusion(self, budget):
        from arc_lab.controller.live import Live

        self.runtime.lost = False
        self.change("pause", revision=4)
        self.p["reserve"] = 80000
        os.environ["TEST_GRANTS"] = json.dumps({"demo": self.p})
        self.change("budget", revision=5, budget=300000)
        self.change("approve", revision=6)
        # The campaign may have already used some of its approved budget.
        prior = 300000 - budget
        self.db.execute("UPDATE arc_campaign SET spent=%s", (prior,))

        def conclude(req, record, call):
            self.assertEqual(req["role"], "mastermind")
            record.update(input_tokens=147000, cached_input_tokens=130000, output_tokens=1000)
            call(
                "goals.review",
                revision=1,
                outcome="retain",
                disposition="needs_direction",
                reason="No further comparisons",
                question="Which dataset next?",
                options="Supply a holdout or a new workload",
                request_id="done",
            )

        self.runtime.skip_queue = True
        self.runtime.adaptive = conclude
        for _ in range(12):
            self.leader.tick()
        w = self.work()
        c = self.db.execute("SELECT * FROM arc_campaign").fetchone()
        self.assertEqual(
            (c["spent"], c["desired"], c["activity"], c["blockers"]),
            (
                prior + 148000,
                "paused" if budget < 148000 else "running",
                "completed" if budget < 148000 else "running",
                [],
            ),
        )
        self.assertEqual((w["state"], w["reserved_tokens"]), ("finished", 0))
        self.assertTrue(w["evidence"])
        self.assertFalse(
            self.db.execute("SELECT concluded FROM arc_cursor").fetchone()["concluded"]
        )
        self.assertEqual(len(self.runtime.sent), 1)
        turn = self.db.execute("SELECT * FROM arc_turn").fetchone()
        # A replacement controller sees only durable state.
        with self.connection() as db, db.transaction():
            fresh = Live(None)
            fresh.settle(db, w, c, "mastermind", turn["job_uid"], turn["receipt"])
            with self.assertRaisesRegex(ValueError, "conflicting settled receipt"):
                fresh.settle(db, w, c, "mastermind", turn["job_uid"],
                             dict(turn["receipt"], input_tokens=1))
        self.assertEqual(self.db.execute("SELECT tokens FROM arc_usage").fetchall(),
                         [{"tokens": 148000}])
        self.assertEqual(self.db.execute("SELECT * FROM arc_campaign").fetchone(), c)

    def test_portable_conclusion_above_cost_estimate(self):
        self.personal_recovery()
        self.runtime.lost = False

        def conclude(req, record, call):
            self.assertEqual(req["role"], "mastermind")
            self.assertEqual(req["packet"]["turn_reserve"], 16000)
            record.update(input_tokens=18000, output_tokens=1000)
            call(
                "goals.review",
                revision=1,
                outcome="retain",
                disposition="needs_direction",
                reason="No further comparisons",
                question="Which dataset next?",
                options="Supply a holdout or a new workload",
                request_id="done",
            )

        self.runtime.skip_queue = True
        self.runtime.adaptive = conclude
        for _ in range(12):
            self.leader.tick()
        row = self.control.campaigns(self.db)[0]
        self.assertEqual(
            (row["spent"], row["activity"], row["blockers"]), (19000, "running", [])
        )
        self.assertEqual(self.work()["reserved_tokens"], 0)
        self.assertEqual(len(self.runtime.sent), 1)

    def test_planner_overrun_can_still_assign(self):
        self.runtime.lost = False
        self.change("pause", revision=4)
        self.change("budget", revision=5, budget=9)
        self.change("approve", revision=6)
        self.runtime.overspent = "mastermind"
        for _ in range(20):
            self.leader.tick()
        self.assertEqual(self.git("show", "arc/research:lookup.txt"), "indexed")
        self.assertEqual(len(self.runtime.sent), 3)
        self.assertEqual(self.control.campaigns(self.db)[0]["spent"], 9)

    def test_worker_overrun_still_grades(self):
        self.runtime.lost = False

        def overrun(req, record, call):
            if req["role"] == "worker":
                record.update(input_tokens=9, output_tokens=1)
        self.runtime.adaptive = overrun
        for _ in range(20):
            self.leader.tick()
        self.assertEqual(self.work()["state"], "finished")
        self.assertEqual(self.git("show", "arc/research:lookup.txt"), "indexed")
        row = self.control.campaigns(self.db)[0]
        self.assertEqual((row["spent"], row["blockers"], row["desired"]), (13, [], "paused"))
        self.assertEqual(len(self.runtime.sent), 3)

    def test_metered_provider_failure_over_estimate(self):
        self.runtime.lost = False

        def fail(req, record, call):
            record.update(state="failed", input_tokens=6)
            record.pop("value", None)
        self.runtime.adaptive = fail
        for _ in range(12):
            self.leader.tick()
        row = self.control.campaigns(self.db)[0]
        self.assertEqual((row["spent"], row["unknowns"]), (7, 0))
        self.assertEqual((row["desired"], row["blockers"]), ("paused", []))
        self.assertIn("budget", [i["cause"] for i in row["recovery"]["incidents"]])
        self.assertEqual(self.work()["reserved_tokens"], 0)
        self.assertEqual(len(self.runtime.sent), 1)

    def test_migrate_settled_conclusion(self):
        from arc_lab.controller import storage

        self.runtime.lost = False
        self.runtime.adaptive = lambda req, record, call: None
        self.historical_block("mastermind")
        from arc_lab.controller import graph

        graph.node(
            self.db,
            "demo",
            "conclusion",
            "Legacy recommendation",
            "done",
            author="mastermind",
            operation=self.work()["operation"],
        )
        self.assertEqual(self.work()["state"], "failed")
        ledger = self.db.execute("SELECT * FROM arc_usage").fetchall()
        # Recreate the pre-ledger deployment used by this upgrade fixture.
        self.db.execute(
            "DROP TABLE arc_schema_migration; ALTER TABLE arc_message DROP COLUMN receipt_checked_at, DROP COLUMN unverified_delivery"
        )
        with self.db.transaction(force_rollback=True):
            self.db.execute("UPDATE arc_usage SET tokens=tokens+1")
            storage.migrate(self.db)
            self.assertEqual(self.work()["state"], "failed")
        storage.migrate(self.db)
        storage.migrate(self.db)
        self.assertEqual(self.work()["state"], "finished")
        self.assertEqual(self.db.execute("SELECT * FROM arc_usage").fetchall(), ledger)
        self.assertEqual(self.db.execute("SELECT desired,activity,blockers FROM arc_campaign").fetchone(),
                         dict(desired="paused", activity="completed", blockers=[]))
        self.assertEqual(len(self.runtime.sent), 1)

    def historical_block(self, role):
        # Reproduce the old post-charge failure only in migration fixtures.
        from arc_lab.controller import live as controller

        original = self.jobs.live.apply_finished

        def old_settlement(db, w, c, current, report_id, result):
            if current == role:
                return controller.block(db, w, current + " failed or exceeded reservation")
            return original(db, w, c, current, report_id, result)

        self.runtime.overspent = role
        with patch.object(self.jobs.live, "apply_finished", old_settlement):
            for _ in range(20):
                self.leader.tick()

    def saved(self, role, both=False):
        from argparse import Namespace
        from arc_lab.controller import saved_plan

        self.runtime.lost = False
        self.change("pause", revision=4)
        self.change("budget", revision=5, budget=10)
        self.change("approve", revision=6)
        self.historical_block(role)
        w = self.work()
        self.assertEqual(w["state"], "failed")
        c = self.db.execute("select * from arc_campaign").fetchone()
        node = self.db.execute("select id from arc_frontier").fetchone()["id"]
        args = Namespace(
            name="demo",
            operation=str(w["operation"]),
            policy=c["approval_binding"],
            revision=c["revision"],
            node=node,
            reserve=4 if role == "mastermind" else 0,
            acknowledge_overrun=0,
            reason="test",
        )
        refs = dict(main=self.tip, research=self.tip, repository="owner/demo")
        with (
            patch.object(saved_plan.enrollment, "verify", return_value=refs),
            patch.dict(os.environ, ARC_RELEASE=w["spec"]["framework"]),
        ):
            for bad in [
                dict(revision=1),
                dict(node=node + 1),
                dict(reserve=5),
                dict(policy="stale"),
            ]:
                with self.assertRaises(ValueError):
                    saved_plan.resume(self.db, Namespace(**(vars(args) | bad)))
            refs["main"] = "f" * 40
            with self.assertRaises(ValueError):
                saved_plan.resume(self.db, args)
            refs["main"] = self.tip
            with self.db.transaction(force_rollback=True):
                self.db.execute(
                    "DELETE FROM arc_usage WHERE operation=%s",
                    (args.operation + ":" + role,),
                )
                with self.assertRaises(ValueError):
                    saved_plan.resume(self.db, args)
            with self.db.transaction(force_rollback=True):
                saved_plan.resume(self.db, args)
            self.assertEqual(self.work()["state"], "failed")
            saved_plan.resume(self.db, args)
            with self.assertRaises(ValueError):
                saved_plan.resume(self.db, args)
            if both:
                self.historical_block("worker")
                c = self.db.execute("select * from arc_campaign").fetchone()
                self.assertEqual(
                    (c["desired"], c["spent"], len(self.runtime.sent)),
                    ("paused", 12, 2),
                )
                args.revision = c["revision"]
                args.reserve = 0
                with self.assertRaises(ValueError):
                    saved_plan.resume(self.db, args)
                args.acknowledge_overrun = 2
                with self.db.transaction(force_rollback=True):
                    self.db.execute("delete from arc_audit where action='resume-plan'")
                    with self.assertRaises(ValueError):
                        saved_plan.resume(self.db, args)
                saved_plan.resume(self.db, args)
        # Publication can immediately reserve another operation. Follow the recovered one.
        for _ in range(20):
            self.leader.tick()
            state = self.db.execute(
                "SELECT state FROM arc_work WHERE operation=%s", (w["operation"],)
            ).fetchone()["state"]
            if state == "finished":
                break
        self.assertEqual(state, "finished")
        self.assertEqual(len(self.runtime.sent), 3)
        c = self.db.execute("select * from arc_campaign").fetchone()
        self.assertEqual(c["budget"], 10)
        self.assertEqual(
            (c["desired"], c["spent"], c["approved"]),
            ("paused", 12, None) if both else ("running", 9, w["spec"]["revision"]),
        )

    def test_saved_double_overrun(self):
        self.saved("mastermind", both=True)

    def test_saved_plan(self):
        self.saved("mastermind")

    def test_saved_patch(self):
        self.saved("worker")

    def test_portable_experiment_and_nomination_without_grant(self):
        from arc_lab.controller import checks

        image = os.getenv("ARC_TEST_CHECKS_IMAGE")
        if image:
            self.runtime = self.jobs.live.agent = self.jobs.live.evaluator = PodmanCluster(image)
            self.runtime.db = lambda: self.db
            self.p["evaluator"] = self.runtime.reference
        self.personal_recovery()
        self.enterContext(
            patch("arc_lab.controller.live.open_repository", self.jobs.live.repository)
        )
        self.enterContext(
            patch(
                "arc_lab.controller.live.publish_accepted", side_effect=AssertionError
            )
        )
        self.runtime.lost = False
        self.runtime.assignment = dict(
            expected_output="experiment",
            targets=["result.json"],
            experiment=dict(
                question="Is the result valid?",
                inputs="fixture",
                protocol="json",
                novelty="first run",
            ),
        )

        def act(request, record, call):
            if not call:
                record.clear()
                record.update(checks.grade(request))
                return
            implementation = self.db.execute(
                "SELECT id FROM arc_node WHERE kind='implementation'"
            ).fetchone()
            measured = self.db.execute(
                "SELECT result FROM arc_measurement WHERE result IS NOT NULL"
            ).fetchone()
            if request["role"] == "mastermind":
                if measured:
                    result = call(
                        "evaluations.request_final",
                        implementation=implementation["id"],
                        reason="Review independently",
                        request_id="grade",
                    )
                    self.assertEqual(result["status"], "pending settlement")
                elif implementation:
                    result = call(
                        "investigations.create",
                        request_id="diagnostic",
                        title="Test result",
                        body="Verify JSON",
                        expected_output="report",
                    )
                    self.assertEqual(result["status"], "committed")
            elif not implementation:
                record["value"]["changes"] = {
                    "result.json": '{"count": 2}',
                    "lookup.txt": "indexed",
                }
            else:
                record["value"]["changes"] = {}
                result = call(
                    "measurements.propose",
                    implementation=implementation["id"],
                    check=dict(
                        path="result.json",
                        test="json-equals",
                        value='{"count":2}',
                        positive='{"count":2}',
                        negative='{"count":3}',
                    ),
                    hypothesis="Two matches",
                    falsifier="Wrong count",
                    request_id="probe",
                )
                self.assertEqual(result, {"status": "pending settlement"})

        self.runtime.adaptive = act
        for _ in range(125):
            self.leader.tick()
            if self.db.execute(
                "SELECT 1 FROM arc_review WHERE result IS NOT NULL"
            ).fetchone():
                break
        grades = [r for r in self.runtime.requests.values() if r["role"] == "grade"]
        self.assertEqual(["measurement" in r for r in grades], [True, False])
        self.assertEqual(
            self.db.execute("SELECT tier FROM arc_method").fetchone()["tier"],
            "experimental",
        )
        self.assertEqual(
            self.db.execute(
                "SELECT result->>'verdict' AS v FROM arc_review"
            ).fetchone()["v"],
            "passed",
        )
        self.assertEqual(self.git("rev-parse", "arc/research"), self.tip)

    def test_adaptive_measurement_and_nomination(self):
        self.adaptive_trial("sorted-only")

    def test_adaptive_passing_nomination(self):
        self.adaptive_trial("indexed")

    def test_adaptive_disagreement(self):
        self.adaptive_trial("sorted-only", reject=True)

    def test_adaptive_forged_pass(self):
        self.adaptive_trial("sorted-only", forge=True)

    def test_adaptive_unknown_dispatch(self):
        self.adaptive_trial("sorted-only", unknown=True)

    def test_adaptive_pause_before_diagnostic(self):
        self.adaptive_trial("sorted-only", pause=True)

    def test_adaptive_integrity_failure(self):
        self.adaptive_trial("sorted-only", bad_control=True)

    def test_knowledge_by_default(self):
        self.assertNotIn("knowledge", self.p)
        self.test_recover()
        self.assertTrue(self.db.execute("SELECT 1 FROM arc_observation LIMIT 1").fetchone())
        self.assertEqual(self.work()["spec"]["director_version"], 7)

    def test_knowledge_standalone(self):
        self.p["knowledge"] = dict(methodology_turns=1, retention=16)
        os.environ["TEST_GRANTS"] = json.dumps({"demo": self.p})
        self.change("pause", revision=4)
        self.change("approve", revision=5)

        def act(request, record, call):
            if not call:
                return
            if request["role"] == "worker":
                record["log"] = [
                    dict(type="command_execution", exit_code=1, output="NEVER_INDEX_ME")
                ] * 80
                args = dict(
                    request_id="idea",
                    subject="Memory",
                    claim="Profile CPU",
                    type="question",
                    conditions="test",
                    reason="Investigate",
                    evidence_ids=[],
                )
                self.assertEqual(
                    call("knowledge.propose_update", **args)["status"],
                    "pending settlement",
                )
                self.assertIn(
                    "error",
                    call("knowledge.propose_update", **dict(args, subject="changed")),
                )
                self.assertIn(
                    "error",
                    call(
                        "knowledge.review",
                        request_id="bad",
                        id=1,
                        decision="validate",
                        expected_revision=1,
                        reason="fake",
                        evidence_ids=[],
                    ),
                )

        self.runtime.adaptive = act
        self.test_recover()
        self.assertEqual(
            self.db.execute("SELECT count(*) n FROM arc_claim").fetchone()["n"], 1
        )
        events = self.db.execute("SELECT * FROM arc_observation").fetchall()
        self.assertEqual(len(events), 16)
        self.assertNotIn("NEVER_INDEX_ME", str(events))
        self.assertIn("omitted", str(events))

    def test_knowledge_receipts(self):
        self.adaptive_trial("sorted-only", knowledge=True)
        from arc_lab.controller import knowledge

        c = "demo"
        db = self.db
        key = db.execute("SELECT id FROM arc_claim").fetchone()["id"]

        def claim():
            return knowledge.read(
                db, c, "knowledge.read", dict(id=key), self.p, self.tip
            )["record"]

        self.assertEqual(claim()["status"], "validated")
        self.assertTrue(claim()["review"])
        db.execute("UPDATE arc_method SET tier='suspended'")
        self.assertEqual(claim()["status"], "stale")
        self.assertEqual(self.git("rev-parse", "arc/research"), self.tip)

    def adaptive_trial(
        self,
        kind,
        reject=False,
        forge=False,
        unknown=False,
        pause=False,
        bad_control=False,
        knowledge=False,
    ):
        """Recover lost diagnostic dispatch and collect votes across leader restarts."""
        import runpy
        from arc_lab.controller import storage, dispatch

        image = os.getenv("ARC_TEST_EVALUATOR_IMAGE")
        # Corrupt-receipt tests deliberately mutate the in-process grader's result.
        if image and not (forge or bad_control):
            self.runtime = self.jobs.live.agent = self.jobs.live.evaluator = (
                PodmanCluster(image)
            )
            self.runtime.db = lambda: self.db
            self.p["evaluator"] = self.runtime.reference
        grade = runpy.run_path(
            str(Path(__file__).resolve().parents[1] / "runner/native/grade-example.py")
        )["grade"]
        self.p.update(
            turns=5,
            budget=100,
            evolution=dict(
                family="lookup.workload.v1",
                nomination=True,
                measurements=1,
                methodology_turns=2,
            ),
        )
        if knowledge:
            self.p["knowledge"] = dict(methodology_turns=2)
        os.environ["TEST_GRANTS"] = json.dumps({"demo": self.p})
        self.change("pause", revision=4)
        self.change("configure", revision=5, turns=5, model="demo")
        self.change("budget", revision=6, budget=100)
        self.change("approve", revision=7)
        self.runtime.lost = False

        def scalar(sql):
            return next(iter(self.db.execute(sql).fetchone().values()))

        def latest(kind):
            return self.db.execute(
                "SELECT max(id) AS id FROM arc_node WHERE kind=%s", (kind,)
            ).fetchone()["id"]

        def act(request, record, call):
            if not call:
                record.update(grade(ws.encode(request), mounted=True))
                if bad_control and "measurement" in request:
                    record["evidence"]["holdout_good"] = 1
                if forge and "measurement" in request:
                    record["verdict"] = "passed"
                return
            profile = request["mcp"]["profile"]
            n = scalar("SELECT count(*) FROM arc_work")

            def submit(tool, **args):
                result = call(tool, request_id=tool, **args)
                self.assertEqual(result, dict(status="pending settlement"))
                self.assertEqual(result, call(tool, request_id=tool, **args))

            self.assertIn(profile, ("analist", "mastermind", "worker"))
            if knowledge:
                key = latest("knowledge_ref")
                if profile == "mastermind" and n == 3:
                    hits = call("observations.search", query="lookup.workload")["items"]
                    self.assertEqual(len(hits), 1)
                    window = call("observations.inspect", id=hits[0]["id"])
                    self.assertEqual(len(window["items"]), 2)
                    self.assertNotIn("holdout", str(window))
                    submit(
                        "knowledge.propose_update",
                        subject="Ordering",
                        claim="Failed on shuffled inputs",
                        conditions="Lookup trial",
                        type="result",
                        reason="Counterexample",
                        evidence_ids=[latest("measurement")],
                    )
                if profile == "analist" and n == 3:
                    self.assertEqual(
                        call("knowledge.search", query="Ordering")["items"][0]["id"],
                        key,
                    )
                    submit(
                        "knowledge.review",
                        id=key,
                        expected_revision=1,
                        decision="validate",
                        reason="Receipt verified",
                        evidence_ids=[],
                    )
                if profile == "mastermind" and n == 4:
                    self.assertEqual(
                        call("knowledge.read", id=key)["record"]["group"], "current"
                    )
                    submit(
                        "knowledge.challenge",
                        id=key,
                        expected_revision=2,
                        reason="Check scope",
                    )
                if profile == "analist" and n == 4:
                    self.assertTrue(call("knowledge.read", id=key)["record"]["review"])
            if profile == "mastermind":
                if n == 2:
                    call(
                        "investigations.create",
                        request_id="measure",
                        title="Measure",
                        body="Run test",
                    )
                if n == 3 and kind == "indexed":
                    submit(
                        "methodology.commission",
                        title="Review lookup",
                        body="Verify controls",
                        target=latest("measurement"),
                    )
                if n == 4:
                    submit(
                        "evaluators.vote",
                        proposal_id=latest("method_proposal"),
                        decision="reject" if reject else "approve",
                        reason="Review",
                    )
                    self.assertIn(
                        "error",
                        call(
                            "evaluators.vote",
                            proposal_id=latest("method_proposal"),
                            decision="approve",
                            reason="Again",
                            request_id="another",
                        ),
                    )
                    submit(
                        "methodology.commission",
                        title="Review proposal",
                        body="Check controls",
                        target=latest("method_proposal"),
                    )
                if n == 5:
                    info = call(
                        "evaluators.inspect", evaluator=latest("evaluator_version")
                    )
                    self.assertEqual(len(info["proposals"][0]["votes"]), 2)
                    self.assertEqual(
                        info["proposals"][0]["status"],
                        "disputed" if reject else "applied",
                    )
                    submit(
                        "evaluations.request_final",
                        implementation=latest("implementation"),
                        reason="Ready",
                    )
            elif n == 1:
                record["value"]["changes"] = {"lookup.txt": kind + "\n"}
            else:
                record["value"]["changes"] = {}
                if n == 2:
                    submit(
                        "measurements.propose",
                        implementation=latest("implementation"),
                        size=32,
                        hypothesis="sorted",
                        falsifier="matches",
                    )
                    self.assertIn(
                        "error",
                        call(
                            "measurements.propose",
                            request_id="second",
                            implementation=latest("implementation"),
                            size=32,
                            hypothesis="sorted",
                            falsifier="matches",
                        ),
                    )
                    self.runtime.lost = True
                elif n == 3:
                    self.assertEqual(profile, "analist")
                    submit(
                        "evaluators.propose",
                        measurement=latest("measurement"),
                        action="promote",
                        reason="Found a real defect",
                    )
                elif n == 4:
                    self.assertEqual(profile, "analist")
                    submit(
                        "evaluators.vote",
                        proposal_id=latest("method_proposal"),
                        decision="approve",
                        reason="Controls passed",
                    )

        self.runtime.adaptive = act
        if unknown:
            observe = self.runtime.observe

            def lose(body, uid):
                key = body["metadata"]["annotations"]["arc.io/spec"]
                if "measurement" in self.runtime.requests[key]:
                    return "unknown", None, None
                return observe(body, uid)

            self.runtime.observe = lose
        original = dispatch.poll
        interrupted = False

        def interrupt(leader, runtime, req, *args, **kwargs):
            nonlocal interrupted
            outcome = original(leader, runtime, req, *args, **kwargs)
            if (
                "measurement" in req
                and outcome
                and outcome[0] == "completed"
                and not interrupted
            ):
                interrupted = True
                raise OSError("disconnected after durable measurement collection")
            return outcome

        self.enterContext(patch.object(dispatch, "poll", interrupt))
        restarted = set()
        for _ in range(120):
            self.leader.tick()
            if pause and scalar("SELECT count(*) FROM arc_measurement"):
                self.change(
                    "pause", revision=scalar("SELECT revision FROM arc_campaign")
                )
                self.leader.tick()
                self.assertEqual(len(self.runtime.sent), 4)
                self.assertEqual(
                    scalar(
                        "SELECT count(*) FROM arc_measurement WHERE request IS NOT NULL"
                    ),
                    0,
                )
                return
            if bad_control and latest("measurement"):
                self.assertEqual(scalar("SELECT tier FROM arc_method"), "suspended")
                self.assertEqual(
                    scalar("SELECT status FROM arc_node WHERE kind='measurement'"),
                    "inconclusive",
                )
                self.assertEqual(scalar("SELECT count(*) FROM arc_review"), 0)
                return
            step = (
                "collected"
                if interrupted and "collected" not in restarted
                else len(self.runtime.sent)
            )
            if step in (4, 5, 9, "collected") and step not in restarted:
                restarted.add(step)
                self.db.close()
                self.db = self.connection()
                storage.migrate(self.db)
                self.leader = self.control.Coordinator(self.db, "restart", self.jobs)
            if scalar("SELECT desired FROM arc_campaign") != "running":
                break
        self.assertFalse(pause or bad_control)
        if forge or unknown:
            for _ in range(3):
                self.leader.tick()
            self.assertEqual(len(self.runtime.sent), 5)
            self.assertEqual(
                scalar("SELECT count(*) FROM arc_work WHERE state='unknown'"), 1
            )
            self.assertEqual(
                scalar("SELECT count(*) FROM arc_measurement WHERE result IS NOT NULL"),
                0,
            )
            self.assertEqual(scalar("SELECT count(*) FROM arc_review"), 0)
            self.assertEqual(self.git("rev-parse", "arc/research"), self.tip)
            return
        if image:
            self.assertEqual(len(self.runtime.headers), 2)
        self.assertEqual(restarted, {4, 5, 9, "collected"})
        self.assertEqual(
            # The final grade wakes the director once beyond the old five-trial limit.
            scalar("SELECT count(*) FROM arc_work WHERE state='finished'"), 6
        )
        self.assertEqual(
            scalar("SELECT count(*) FROM arc_measurement WHERE result IS NOT NULL"), 1
        )
        self.assertEqual(
            scalar("SELECT count(*) FROM arc_compute WHERE role='measurement'"), 1
        )
        self.assertEqual(
            scalar("SELECT status FROM arc_node WHERE kind='measurement'"),
            "counterexample" if kind == "sorted-only" else "no_counterexample",
        )
        self.assertEqual(
            scalar("SELECT tier FROM arc_method"),
            "experimental" if reject else "validated",
        )
        self.assertEqual(scalar("SELECT count(*) FROM arc_method_vote"), 2)
        self.assertEqual(scalar("SELECT count(*) FROM arc_review"), 1)
        self.assertEqual(
            scalar("SELECT status FROM arc_node WHERE kind='evaluation'"),
            "failed" if kind == "sorted-only" else "passed",
        )
        self.assertEqual(
            self.git("show", "arc/research:lookup.txt"),
            "linear" if kind == "sorted-only" else "indexed",
        )
        self.assertEqual(self.git("rev-parse", "main"), self.tip)
        self.assertEqual(len(self.runtime.sent), 12)

    def test_recover(self):
        for i in range(25):
            self.leader.tick()
            if self.runtime.sent:
                break
        self.assertEqual(len(self.runtime.sent), 1)
        self.db.close()
        self.db = self.connection()
        self.leader = self.control.Coordinator(self.db, "new", self.jobs)
        for _ in range(20):
            self.leader.tick()
        self.assertEqual(self.work()["state"], "finished")
        self.assertEqual(self.git("show", "arc/research:lookup.txt"), "indexed")
        self.assertEqual(len(self.runtime.sent), 3)
        self.assertEqual(self.control.campaigns(self.db)[0]["spent"], 6)

    def test_collected_before_upgrade_uses_original_prompt(self):
        from arc_lab.controller import dispatch

        original = dispatch.poll

        def interrupt(*args, **kwargs):
            outcome = original(*args, **kwargs)
            if outcome and outcome[0] == "completed":
                raise OSError("lost after durable collection")
            return outcome

        with patch.object(dispatch, "poll", interrupt):
            for _ in range(14):
                self.leader.tick()
                if self.db.execute(
                    "SELECT 1 FROM arc_workspace WHERE state='collected'"
                ).fetchone():
                    break
        self.change("pause", revision=4)
        self.db.close()
        self.db = self.connection()
        self.leader = self.control.Coordinator(self.db, "B", self.jobs)
        with (
            patch(
                "arc_lab.controller.live.packet",
                side_effect=AssertionError("prompt rebuilt"),
            ),
            patch("time.time", return_value=2**40),
        ):
            for _ in range(3):
                self.leader.tick()
        row = self.control.campaigns(self.db)[0]
        self.assertEqual(
            (row["desired"], row["spent"], row["unknowns"]), ("paused", 3, 0)
        )
        self.assertEqual(len(self.runtime.sent), 1)

    def test_interactive_history(self):
        from arc_lab.controller import graph
        from arc_lab.controller.mcp import api

        with self.db.transaction():
            old = graph.add(
                self.db,
                "demo",
                dict(kind="finding", title="Earlier result", body="unordered samples"),
                "worker",
            )
            grade = graph.node(
                self.db,
                "demo",
                "evaluation",
                "Independent evaluation",
                "protected grader marker",
                author="evaluator",
                status="passed",
            )
            graph.edge(self.db, "demo", grade, old, "tests")
            for i in range(30):
                graph.add(
                    self.db, "demo", dict(kind="question", title=f"Other {i}"), "worker"
                )

        for role in ("mastermind", "worker"):
            for _ in range(12):
                self.leader.tick()
                if self.db.execute(
                    "SELECT 1 FROM arc_turn WHERE role=%s AND state='submitted'",
                    (role,),
                ).fetchone():
                    break
            else:
                self.fail(f"{role} did not start")
            request = next(
                r for r in self.runtime.requests.values() if r["role"] == role
            )
            self.assertNotIn("unordered samples", json.dumps(request["packet"]))
            token = request["mcp"]["token"]

            def call(tool, **arguments):
                return api.call(self.db, token, dict(name=tool, arguments=arguments))

            (match,) = call("research.search", query="unordered")["matches"]
            self.assertEqual(match["id"], old)
            self.assertEqual(
                call("research.get_node", node=old)["node"]["body"], "unordered samples"
            )
            (result,) = call("research.get_related", node=old)["matches"]
            self.assertEqual(result["id"], grade)
            evidence = call("research.get_evidence", node=grade)
            self.assertEqual(evidence["node"]["status"], "passed")
            self.assertNotIn("protected grader marker", json.dumps(evidence))
            self.assertEqual(call("research.search", query="protected")["matches"], [])
            self.assertIn(
                "error",
                api.call(
                    self.db,
                    "0" * 64,
                    dict(name="research.search", arguments=dict(query="unordered")),
                ),
            )

    def test_briefing_with_many_summaries_and_queued_items(self):
        from arc_lab.controller import graph
        from arc_lab.controller.mcp import operations

        with self.db.transaction():
            for i in range(30):
                graph.add(
                    self.db,
                    "demo",
                    dict(kind="investigation", title=f"Task {i}"),
                    "mastermind",
                )
            bare = graph.context(self.db, "demo")
            self.assertFalse(bare["summary"])
            self.assertEqual(bare["frontier_count"], 30)
            self.assertEqual(len(bare["frontier"]), 20)
            for role in ("mastermind", "worker"):
                turn = dict(role=role, campaign="demo")
                hint = bare["frontier_more"]
                page = operations.invoke(self.db, turn, hint["tool"], hint["arguments"])
                found = list(page["items"])
                while page["next_before"]:
                    page = operations.invoke(
                        self.db, turn, hint["tool"], dict(before=page["next_before"])
                    )
                    found.extend(page["items"])
                self.assertEqual(len({item["id"] for item in found}), 30)
            for i in range(30):
                graph.add(
                    self.db,
                    "demo",
                    dict(kind="summary", title="Past summary", body=f"obsolete {i}"),
                    "mastermind",
                )
            graph.add(
                self.db,
                "demo",
                dict(kind="summary", title="Latest", body="x" * 3000),
                "mastermind",
            )
            ctx = graph.context(self.db, "demo")
            self.assertEqual(ctx["summary"], "x" * 2500)
            self.assertNotIn("obsolete", json.dumps(ctx))

    def test_full_output_inventory(self):
        from arc_lab.controller import graph
        from arc_lab.controller.mcp import artifacts

        self.runtime.extra_outputs = {
            f"binary-{i}.bin": base64.b64encode(bytes([0, i])).decode()
            for i in range(63)
        }
        for _ in range(25):
            self.leader.tick()
        ctx = graph.context(self.db, "demo")
        report = next(n for n in ctx["nodes"] if n["kind"] == "report")
        self.assertEqual(report["metadata"]["file_count"], 64)
        self.assertNotIn("binary-", json.dumps(ctx))
        args = dict(report_id=report["id"])
        files = {}
        for _ in range(8):
            page = artifacts.page(self.db, "demo", args)
            self.assertEqual(len(page["files"]), 8)
            files.update({r["name"]: r for r in page["files"]})
            args["before"] = page["next_before"]
        self.assertIsNone(args["before"])
        self.assertEqual(len(files), 64)
        self.assertEqual(files["sample.bin"]["media_type"], "text/plain")
        binary = files["binary-12.bin"]
        self.assertEqual(binary["media_type"], "application/octet-stream")
        handoff = {}
        artifacts.attach(self.db, "demo", [binary["id"]], handoff)
        self.assertEqual(handoff, {"binary-12.bin": bytes([0, 12])})
        retries = self.db.execute(
            "SELECT request_hash,reference_ids FROM arc_mcp_call WHERE tool='investigations.create' AND NOT failed"
        ).fetchall()
        self.assertEqual(len(retries), 2)
        self.assertEqual(retries[0], retries[1])
        self.assertEqual(len(retries[0]["reference_ids"]), 1)
        self.assertNotIn("queue", retries[0]["request_hash"])

    def test_citations(self):
        from arc_lab.controller import graph

        for _ in range(25):
            self.leader.tick()
        nodes = self.db.execute(
            "SELECT kind,id FROM arc_node WHERE kind IN ('citation','report')"
        ).fetchall()
        refs = [
            graph.public_artifact(self.db, "demo", r["id"])
            for r in nodes
            if r["kind"] == "citation"
        ]
        self.assertEqual(len(refs), 1)
        self.assertEqual(refs[0]["sha256"], ws.digest(bytes(range(256))))
        self.assertEqual(refs[0]["size"], 256)
        report = next(r["id"] for r in nodes if r["kind"] == "report")
        from arc_lab.controller.mcp import api, artifacts

        ctx = graph.context(self.db, "demo")
        self.assertNotIn("unique-output-marker", str(ctx))
        self.assertEqual(
            next(n for n in ctx["nodes"] if n["id"] == report)["metadata"][
                "file_count"
            ],
            1,
        )
        (item,) = artifacts.page(self.db, "demo", dict(report_id=report))["files"]
        self.assertEqual(
            artifacts.read(self.db, "demo", dict(id=item["id"], limit=6))["text"],
            "unique",
        )
        with self.assertRaises(ValueError):
            artifacts.content(self.db, "foreign", item["id"])
        files = {}
        artifacts.attach(self.db, "demo", [item["id"]], files)
        self.assertEqual(files, {"sample.bin": b"unique-output-marker"})
        for req in self.runtime.requests.values():
            if "mcp" in req:
                self.assertIn(
                    "error",
                    api.call(
                        self.db,
                        req["mcp"]["token"],
                        dict(name="investigations.list", arguments={}),
                    ),
                )
        with self.assertRaises(ValueError):
            graph.public_artifact(self.db, "demo", report)

    def test_lost_integrity(self):
        self.runtime.corrupt = True
        for _ in range(20):
            self.leader.tick()
        self.assertEqual(self.work()["state"], "unknown")
        self.assertEqual(len(self.runtime.sent), 1)
        self.assertEqual(self.git("rev-parse", "arc/research"), self.tip)

    def test_retire_only_verified_expired_claims(self):
        from unittest.mock import Mock

        from arc_lab.controller import retention as r

        for _ in range(20):
            self.leader.tick()
        row, *others = r.candidates(self.db)
        self.assertEqual(len(others), 2)
        io = Mock()
        io.claims.return_value = (str(row["claim_uid"]), str(row["output_uid"]))
        self.assertEqual(r.disposition(self.db, row, io), "retained")
        with patch("time.time", return_value=2**40):
            io.busy.return_value = True
            self.assertEqual(r.disposition(self.db, row, io), "in-use")
            io.busy.return_value = False
            io.api.side_effect = [
                dict(metadata=dict(uid=str(row["claim_uid"]), resourceVersion="1")),
                None,
                OSError("lost"),
            ]
            with self.assertRaises(OSError):
                r.retire(self.db, row, io)
            row = r.candidates(self.db)[0]
            self.assertEqual(row["state"], "cleaning")
            io.api.side_effect = [None, dict(metadata=dict(uid=uid()))]
            with self.assertRaises(ValueError):
                r.retire(self.db, row, io)
            io.api.side_effect = [None, None]
            r.retire(self.db, row, io)
        self.assertEqual(len(r.candidates(self.db)), 2)
        self.assertTrue(any(x["category"] == "result" for x in r.report(self.db)))
