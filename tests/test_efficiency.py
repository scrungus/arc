import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from runner.efficiency import grader, metrics, report, trial, workloads


class Efficiency(unittest.TestCase):
    def test_sparse_keys_preserve_workload_and_misses(self):
        rows, ops = grader.inputs("A", "miss", 17, 1009)
        self.assertEqual(rows[1], (1002, 16))
        self.assertTrue(all((k + 7) % 1009 == 1 for _, k, _ in ops))
        with self.assertRaises(ValueError):
            grader.inputs("A", "miss", 17, 1)

    def test_controls(self):
        for source, expected in [
            (workloads.BROKEN, False),
            (workloads.BASE, True),
            (workloads.CONTROL, True),
            (workloads.MUTABLE, True),
        ]:
            # Only these fixed, trusted fixture definitions run in the test process.
            scope = {}
            exec(source, scope)  # noqa: S102 - fixed test sources only
            self.assertEqual(
                grader.correctness(
                    scope["Index"], 19, source in (workloads.CONTROL, workloads.MUTABLE)
                ),
                expected,
            )
        with self.assertRaises(ValueError):
            workloads.files("C")

    def test_quality_before_speed(self):
        def record(read=100, mixed=100):
            runs = {k: {"ns": read, "digest": k} for k in grader.READS}
            runs.update({k: {"ns": mixed, "digest": k} for k in grader.MIXED})
            return {"correct": True, "runs": runs, "rss_kib": 128 * 1024}

        reference = record()
        fast = record(70, 60)
        prior = record(65)
        self.assertTrue(grader.score("C", reference, fast, prior)["passed"])
        for candidate in [
            record(80, 50),
            record(65, 80),
            dict(fast, rss_kib=256 * 1024),
            {"correct": False},
        ]:
            self.assertFalse(grader.score("C", reference, candidate, prior)["passed"])
        fast["runs"]["heavy"]["digest"] = "wrong"
        self.assertFalse(grader.score("C", reference, fast, prior)["passed"])

    def test_follow_up_requires_the_same_accepted_source_and_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp) / "repo"
            trial.prepare(tree, "B")
            prior = {
                "stage": "B",
                "seed": 19,
                "cpu": 3,
                "image": "img",
                "result": {"passed": True},
                "repeats": 5,
                "source": trial.digest(workloads.BASE),
            }
            self.assertEqual(trial.prepare(tree, "C", prior), workloads.goal("C"))
            with patch.object(trial.grade_linux, "grade") as run:
                with self.assertRaises(ValueError):
                    trial.evaluate(tree, "C", 23, "img", 3, prior)
                with self.assertRaises(ValueError):
                    trial.evaluate(tree, "C", 19, "img", 3, prior, stride=1009)
                (tree / "README.md").write_text("changed")
                with self.assertRaises(ValueError):
                    trial.evaluate(tree, "C", 19, "img", 3, prior)
                run.assert_not_called()
            (tree / "index.py").write_text(workloads.BROKEN)
            with self.assertRaises(ValueError):
                trial.prepare(tree, "C", prior)

    def test_receipts(self):
        a = {"input_tokens": 100, "output_tokens": 20, "cached_input_tokens": 80}
        b = {"input_tokens": 160, "output_tokens": 25, "cached_input_tokens": 135}
        c = metrics.delta(b, a)
        self.assertEqual(
            c, {"input_tokens": 60, "output_tokens": 5, "cached_input_tokens": 55}
        )
        rates = (200, 10, 1000)
        rows = [dict(a, key="plan"), dict(c, key="worker"), dict(c, key="worker")]
        result = metrics.summary(rows, rates)
        self.assertEqual(result["tokens"], 185)
        self.assertEqual(result["weighted_credits"], 0.03135)
        with self.assertRaises(ValueError):
            metrics.delta(a, b)
        with self.assertRaises(ValueError):
            metrics.summary(rows + [dict(b, key="plan")], rates)
        del a["cached_input_tokens"]
        self.assertIsNone(
            metrics.summary([dict(a, key="x")], rates)["weighted_credits"]
        )

    def test_follow_up_cost_includes_failed_baselines(self):
        def row(pair, stage, passed):
            usage = {
                "key": f"{pair}-{stage}",
                "input_tokens": 10,
                "output_tokens": 1,
                "cached_input_tokens": 0,
            }
            return {
                "arm": "arc",
                "pair": pair,
                "stage": stage,
                "passed": passed,
                "usage": [usage],
            }

        reused = row(1, "A", True)
        with self.assertRaises(ValueError):
            report.aggregate([reused, dict(reused, pair=2)])
        b = row(1, "B", True)
        rejected = row(2, "B", False)
        c = row(1, "C", True)
        results = report.report([b, rejected, c], (200, 10, 1000))
        self.assertEqual(results["arc/B+C"]["attempts"], 2)
        self.assertEqual(results["arc/B+C"]["tokens_per_success"], 33)
        with self.assertRaises(ValueError):
            report.aggregate([b, rejected])
        with self.assertRaises(ValueError):
            report.aggregate([c])

    def test_weekly_resolution(self):
        a = {"reset": 200, "sampled": 100, "used": 2}
        b = {"reset": 200, "sampled": 110, "used": 3}
        self.assertEqual(metrics.weekly_change(a, b), 1)
        for unknown in (None, a, dict(b, reset=300), dict(b, sampled=205)):
            self.assertIsNone(metrics.weekly_change(a, unknown))
