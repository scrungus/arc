import json
import tempfile
import unittest

from arc_lab.core import Lab
from arc_lab.gateway import call


class ApprovedCandidates(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.lab = Lab(self.tmp.name)
        self.addCleanup(self.lab.db.close)

    def campaign(self, task, choices):
        c = self.lab.create(b"# Compare synthetic candidates", task)
        self.lab.configure(c, task, len(choices), "mock", candidates=choices)
        self.lab.action(c, "approve", self.lab.verify(c))
        return c

    def test_scope_and_independent_evaluation(self):
        for task in ("signal", "lookup", "count"):
            c = self.campaign(task, ["memoize"])
            for op in ("check", "submit"):
                with self.assertRaises(ValueError):
                    call(self.lab, c, op, {"method": "index"})
            with self.assertRaises(ValueError):
                self.lab.prioritize(c, "index")
            r = self.lab.run(c)
            self.assertEqual(len(r["jobs"]), 1)
            j = r["jobs"][0]
            self.assertEqual((j["method"], j["reason"]), ("memoize", "accepted"))
            ev = r["evidence"][j["artifact"]]
            for split in ("raw", "confirmation"):
                for baseline, treatment in zip(
                    ev[split]["scan"], ev[split]["memoize"], strict=True
                ):
                    self.assertEqual(treatment["errors"], 0)
                    self.assertLess(treatment["inspections"], baseline["inspections"])

    def test_incumbent_is_order_independent(self):
        for order in (["index", "memoize"], ["memoize", "index"]):
            r = self.lab.run(self.campaign("count", order))
            self.assertEqual([j["method"] for j in r["jobs"]], order)
            self.assertEqual(self.lab.job(r["incumbent"])["method"], "index")
            self.assertTrue(all(j["reason"] == "accepted" for j in r["jobs"]))
            outcomes = [
                json.loads(e["body"]) for e in r["timeline"] if e["kind"] == "accepted"
            ]
            self.assertEqual(outcomes[-1]["promoted"], order[-1] == "index")
