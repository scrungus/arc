import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from arc_lab import dev_cpu
from arc_lab.core import Lab


class DeveloperCPU(unittest.TestCase):
    def test_boundaries(self):
        job = dev_cpu.template()
        spec = job["spec"]["template"]["spec"]
        self.assertEqual(spec["serviceAccountName"], "arc-controller")
        self.assertFalse(spec["automountServiceAccountToken"])
        self.assertEqual(
            spec["volumes"][0]["projected"]["sources"][0]["serviceAccountToken"][
                "expirationSeconds"
            ],
            600,
        )
        self.assertLessEqual(job["spec"]["activeDeadlineSeconds"], 420)
        compile(spec["containers"][0]["command"][-1], "controller", "exec")

    def test_recovery_does_not_open_cluster_client(self):
        with tempfile.TemporaryDirectory() as home:
            lab = Lab(home)
            slot = lab.home / "dev-cpu"
            run = slot / "1000000000-test"
            run.mkdir(parents=True)
            (slot / "active").write_text(str(run))
            (run / "authority").write_text(dev_cpu.contract())
            (run / "request").write_text("brief")
            (run / "observed").write_text('{"sum_squares":5559680}')
            with patch.object(dev_cpu, "command", side_effect=AssertionError):
                a = dev_cpu.job(lab, "brief", dev_cpu.EVALUATOR)
                self.assertEqual(dev_cpu.status(lab)["evidence"], a["evidence"])
                with self.assertRaises(ValueError):
                    dev_cpu.job(lab, "other", dev_cpu.EVALUATOR)
                (run / "observed").write_text('{"sum_squares":true}')
                with self.assertRaises(ValueError):
                    dev_cpu.status(lab)
