import json
import os
import unittest

import test_mounted
from arc_lab.controller import turn_output


def assignment(**changes):
    return dict(
        dict(
            title="Faster lookup",
            body="Implement the index",
            expected_output="implementation",
            targets=["lookup.txt"],
            rationale="Current implementation is linear",
            alternative=None,
            sources=[],
            depends_on=[],
            replicates=None,
            experiment=None,
            combine=[],
            environment_requirements=[],
            early_escalations=[],
        ),
        **changes,
    )


def bundle(*items):
    return dict(
        decision="assign", report="Test indexing", sources=[], assignments=list(items)
    )


class Contract(unittest.TestCase):
    def test_installation_selectors(self):
        from arc_lab.controller.mcp import registry
        schema = turn_output.schema("mastermind")
        for tools in ([], ["go@1"], ["pip-example@2.1"]):
            registry.validate(schema, bundle(assignment(environment_requirements=tools)))
        with self.assertRaises(ValueError):
            registry.validate(schema, bundle(assignment(environment_requirements=["Python 3.11+", "Standard library only"])))

    def test_invalid_final_preserves_receipt(self):
        for raw in (
            "{}",
            '{"report":"x","report":"y","finding":null}',
            '{"report":"x","finding":null,"extra":true}',
        ):
            result = dict(state="finished", input_tokens=40, value=dict(report=raw))
            turn_output.extract(result, "worker")
            self.assertEqual(result["submission"], {})
            self.assertEqual(result["input_tokens"], 40)


@unittest.skipUnless(
    os.getenv("ARC_TEST_POSTGRES") == "1", "disposable PostgreSQL required"
)
class Decisions(unittest.TestCase):
    connection = test_mounted.Mounted.connection
    change = test_mounted.Mounted.change
    work = test_mounted.Mounted.work
    setUp = test_mounted.Mounted.setUp

    def drive(self, payload, until="mastermind", intervene=None):
        self.runtime.skip_queue = True
        self.runtime.lost = False

        def answer(req, record, call):
            if req["role"] == "grade":
                return
            if intervene:
                intervene()
            data = (
                payload
                if req["role"] == "mastermind"
                else dict(
                    report="Indexed",
                    method="index",
                    checks="local",
                    limitations="synthetic",
                    sources=[],
                    finding=dict(
                        title="Index created",
                        body="Local check passed",
                        limitations="Synthetic",
                        sources=[],
                        existing=None,
                    ),
                )
            )
            record["value"]["report"] = json.dumps(data)
            turn_output.extract(record, req["role"])
            record["checkpoint"] = ("a" if req["role"] == "mastermind" else "b") * 64

        self.runtime.adaptive = answer
        for _ in range(30):
            self.leader.tick()
            rows = self.db.execute(
                "SELECT metadata FROM arc_node WHERE kind='disposition' ORDER BY id"
            ).fetchall()
            if rows and (
                until == "mastermind"
                or self.db.execute(
                    "SELECT 1 FROM arc_node WHERE kind='acceptance'"
                ).fetchone()
            ):
                return rows[0]["metadata"]
        self.fail(str(self.work())[:320])

    def test_atomic_bundle(self):
        bad = assignment(title="Out of scope", targets=["other.txt"])
        outcome = self.drive(bundle(assignment(), bad))
        self.assertEqual(outcome["status"], "rejected")
        self.assertFalse(self.db.execute("SELECT 1 FROM arc_frontier").fetchone())
        self.assertEqual(
            self.db.execute("SELECT spent FROM arc_campaign").fetchone()["spent"], 3
        )

    def test_duplicate(self):
        outcome = self.drive(bundle(assignment(), assignment()))
        self.assertEqual(outcome["status"], "committed", outcome)
        self.assertEqual(outcome["items"][0]["id"], outcome["items"][1]["id"])
        self.assertTrue(outcome["items"][1]["reused"])

    def test_bundle_and_worker(self):
        outcome = self.drive(bundle(assignment()), "grade")
        self.assertEqual(outcome["status"], "committed", outcome)
        self.assertTrue(
            self.db.execute(
                "SELECT 1 FROM arc_node WHERE kind='finding' AND author='worker'"
            ).fetchone()
        )
        self.assertEqual(len(self.runtime.sent), 3)
        self.assertEqual(
            self.db.execute("SELECT count(*) n FROM arc_usage").fetchone()["n"], 2
        )

    def test_siblings_require_authorizing_decision(self):
        from arc_lab.controller import scheduling, graph

        second = assignment(
            title="Assess alternatives",
            body="Compare algorithms",
            targets=[],
            expected_output="report",
        )
        outcome = self.drive(bundle(assignment(), second))
        self.assertEqual(outcome["status"], "committed", outcome)
        first, other = outcome["items"]
        self.assertNotEqual(first["id"], other["id"])
        c = self.db.execute("SELECT * FROM arc_campaign").fetchone()
        for item in (first, other):
            self.assertIsNotNone(scheduling.parent(self.db, c, item["id"]))
        graph.node(
            self.db,
            c["name"],
            "control",
            "Changed direction",
            "Stop",
            author="operator",
        )
        self.assertIsNone(scheduling.parent(self.db, c, other["id"]))

    def test_competing_hypotheses(self):
        other = assignment(
            title="Alternative",
            body="Compare memory",
            alternative="Measure a different space tradeoff",
        )
        result = self.drive(bundle(assignment(), other))
        self.assertEqual(result["status"], "committed", result)
        self.assertEqual(len({x["id"] for x in result["items"]}), 2)

    def test_conflict_once(self):
        other = assignment(title="Alternative", body="Compare memory")
        result = self.drive(bundle(assignment(), other))
        self.assertEqual(result["status"], "held", result)
        self.assertEqual(result["conflicts"], [])
        for _ in range(25):
            self.leader.tick()
        self.assertFalse(self.db.execute("SELECT 1 FROM arc_frontier").fetchone())
        self.assertEqual(
            self.db.execute(
                "SELECT count(*) n FROM arc_node WHERE kind='constraint'"
            ).fetchone()["n"],
            1,
        )
        self.assertEqual(len(self.runtime.sent), 2)

    def test_batched_reads_and_duplicate_settlement(self):
        from arc_lab.controller import decisions
        from arc_lab.controller.mcp import operations

        payload = bundle(assignment())
        result = self.drive(payload)
        w = self.db.execute("SELECT * FROM arc_work LIMIT 1").fetchone()
        c = self.db.execute("SELECT * FROM arc_campaign").fetchone()
        report = self.db.execute(
            "SELECT id FROM arc_node WHERE kind='decision'"
        ).fetchone()["id"]
        reads = [
            dict(name=name, arguments=json.dumps(a))
            for name, a in [
                ("research.get_node", dict(node=report)),
                ("research.get_node", dict(node=9223372036854775807)),
                ("research.search", dict(query="no_matching_evidence_xyz")),
                (
                    "investigations.create",
                    dict(title="hidden", body="unsafe", request_id="hidden"),
                ),
            ]
        ]
        entries = operations.invoke(
            self.db, dict(w, role="mastermind"), "tools.batch", dict(reads=reads)
        )
        self.assertEqual(
            [e["status"] for e in entries["results"]], ["ok", "failed", "ok", "failed"]
        )
        self.assertEqual(
            decisions.settle(self.db, w, c, "mastermind", report, payload), result
        )
        with self.assertRaises(ValueError):
            decisions.settle(
                self.db, w, c, "mastermind", report, dict(payload, report="changed")
            )
        self.assertEqual(
            self.db.execute("SELECT count(*) n FROM arc_frontier").fetchone()["n"], 1
        )

    def test_only_accepted_worker_and_its_planner_can_continue(self):
        from arc_lab.controller import continuity, live

        self.drive(bundle(assignment()), "grade")
        c = self.db.execute("SELECT * FROM arc_campaign").fetchone()
        accepted = self.db.execute(
            "SELECT body FROM arc_node WHERE kind='acceptance'"
        ).fetchone()["body"]
        for row in self.db.execute(
            "SELECT w.spec,t.role,w.operation FROM arc_work w JOIN arc_turn t USING(operation)"
        ):
            role = row["role"]
            req = live.packet(row["spec"], role, row["spec"].get("plan"))
            req["packet"]["snapshot"]["base"] = accepted
            continuity.bind(self.db, c, row, req)
            self.assertEqual(req["packet"]["history"]["parent"], str(row["operation"]))
            self.assertEqual(
                req["packet"]["history"]["ticket"],
                ("a" if role == "mastermind" else "b") * 64,
            )
            req["packet"]["snapshot"]["base"] = "0" * 40
            continuity.bind(self.db, c, row, req)
            self.assertNotIn("parent", req["packet"]["history"])

    def test_new_evidence_holds_entire_decision(self):
        from arc_lab.controller import graph

        ids = []

        def change():
            ids.append(
                graph.node(
                    self.db,
                    "demo",
                    "constraint",
                    "Changed premise",
                    "Different inputs",
                    author="controller",
                )
            )

        second = assignment(
            title="Independent",
            body="check order",
            targets=[],
            expected_output="report",
        )
        result = self.drive(bundle(assignment(), second), intervene=change)
        self.assertEqual(result["status"], "held")
        self.assertEqual(result["conflicts"], ids)
        self.assertFalse(self.db.execute("SELECT 1 FROM arc_frontier").fetchone())
        self.assertEqual(
            self.db.execute("SELECT spent FROM arc_campaign").fetchone()["spent"], 3
        )
