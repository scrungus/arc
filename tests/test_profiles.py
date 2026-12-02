import tempfile
import unittest

from arc_lab.core import Lab
from arc_lab.gpu import RESOURCE, template
from arc_lab.profiles import job, setup


class ProfileTests(unittest.TestCase):
    def test_setup_and_submission(self):
        with tempfile.TemporaryDirectory() as tmp:
            lab = Lab(tmp)
            self.addCleanup(lab.db.close)
            with self.assertRaisesRegex(ValueError, "setup"):
                job(lab, "Count", "cpu", "count@1")
            setup(lab, "cpu", 1)
            with self.assertRaisesRegex(ValueError, "evaluator"):
                job(lab, "Count", "cpu", "arbitrary")
            report = job(lab, "Count", "cpu", "count@1")
            self.assertEqual(report["state"], "completed")
            self.assertEqual(len(report["jobs"]), 3)
            self.assertEqual(setup(lab, "cpu", 1)["remaining_jobs"], 0)
            with self.assertRaisesRegex(ValueError, "exhausted"):
                job(lab, "Count", "cpu", "count@1")

    def test_gpu_shape(self):
        name = "arc-0123456789abcdef"
        with self.assertRaises(ValueError):
            template(name, "arbitrary:latest")
        pod = template(name, "example/worker@sha256:" + "a" * 64)["spec"]["template"][
            "spec"
        ]
        self.assertFalse(pod["automountServiceAccountToken"])
        self.assertNotIn("volumes", pod)
        self.assertEqual(pod["containers"][0]["resources"]["limits"][RESOURCE], "1")

    def test_evaluator_revision_and_protected_fields(self):
        import hashlib
        import json
        from pathlib import Path

        from arc_lab.profiles import approve_version

        with tempfile.TemporaryDirectory() as tmp:
            lab = Lab(tmp)
            self.addCleanup(lab.db.close)
            setup(lab, "cpu", 2)
            original = job(lab, "Count", "cpu", "count@1")
            path = Path(tmp) / "proposal.json"
            spec = {"version": "count@2", "parent": "count@1", "seeds": [7, 8]}

            def approve(data):
                path.write_text(json.dumps(data))
                return approve_version(
                    lab, path, hashlib.sha256(path.read_bytes()).hexdigest()
                )

            with self.assertRaisesRegex(ValueError, "only"):
                approve({**spec, "holdout": [1]})
            approve(spec)
            report = job(lab, "Count", "cpu", "count@2")
            self.assertEqual(report["manifest"]["seeds"], [7, 8])
            self.assertEqual(len(report["jobs"]), len(original["jobs"]))
            self.assertEqual(
                report["manifest"]["evaluation_contract"]["parent"], "count@1"
            )

    def test_gpu_reservation_and_recovery(self):
        from pathlib import Path
        from unittest.mock import patch

        from arc_lab.gpu import inspect_gpu, setup_gpu, submit_gpu

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("arc_lab.gpu.Cluster") as adapter,
        ):
            lab = Lab(tmp)
            self.addCleanup(lab.db.close)
            cluster = adapter.return_value
            cluster.config = str(Path(tmp) / "scoped")
            setup_gpu(lab, cluster.config, "example/worker@sha256:" + "a" * 64, 1)
            cluster.create.side_effect = TimeoutError()
            with self.assertRaisesRegex(ValueError, "unresolved"):
                submit_gpu(lab, "Check CUDA", "cuda-squares@1")
            with self.assertRaisesRegex(ValueError, "reserved"):
                submit_gpu(lab, "Check CUDA", "cuda-squares@1")
            name = lab.db.execute("SELECT name FROM gpu_attempts").fetchone()[0]
            import json

            cluster.call.return_value = json.dumps(
                {
                    "metadata": {"labels": {"arc-attempt": name}},
                    "status": {"succeeded": 1},
                }
            )
            cluster.result.return_value = {
                "sum_squares": sum(i * i for i in range(256))
            }
            self.assertEqual(inspect_gpu(lab, name)["state"], "completed")
            with self.assertRaisesRegex(ValueError, "exhausted"):
                submit_gpu(lab, "Check CUDA", "cuda-squares@1")
