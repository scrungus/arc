import tempfile
import unittest
from unittest.mock import patch

from arc_lab.core import Lab
from arc_lab import offline_gpu as gpu


class OfflineGpuTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.lab = Lab(temp.name)
        self.addCleanup(self.lab.db.close)
        gpu.tables(self.lab)
        self.image = "sha256:" + "a" * 64
        self.lab.db.execute(
            "INSERT INTO offline_gpu_profile VALUES(1,?,?,1)",
            (self.image, gpu.contract()),
        )

    def test_controller_validates_every_device_word_and_records_evidence(self):
        raw = "Test GPU\n" + " ".join(["7"] * 64)
        with patch.object(gpu, "execute", return_value=raw) as executor:
            receipt = gpu.job(self.lab, "Check readback", gpu.VERSION)
            executor.assert_called_once_with(self.image, "measure")
            self.assertEqual(receipt["checksum"], 448)
            self.assertIn(
                raw.splitlines()[1].encode(), self.lab.read(receipt["artifact"])
            )
            with self.assertRaisesRegex(ValueError, "exhausted"):
                gpu.job(self.lab, "Repeat", gpu.VERSION)

    def test_equal_checksum_cannot_replace_word_gate(self):
        with patch.object(
            gpu,
            "execute",
            return_value="Test GPU\n" + " ".join(["6", "8"] + ["7"] * 62),
        ):
            with self.assertRaisesRegex(ValueError, "gate failed"):
                gpu.job(self.lab, "Check", gpu.VERSION)
        row = self.lab.db.execute(
            "select state,artifact from offline_gpu_runs"
        ).fetchone()
        self.assertEqual(row[0], "failed")
        self.assertIn(b'"raw"', self.lab.read(row[1]))

    def test_unapproved_version_and_unresolved_attempt_block_dispatch(self):
        with patch.object(gpu, "execute") as executor:
            with self.assertRaises(ValueError):
                gpu.job(self.lab, "Check", "cuda-words@2")
            self.lab.db.execute(
                "INSERT INTO offline_gpu_runs VALUES('old','','running','','',0,NULL,NULL)"
            )
            with self.assertRaisesRegex(ValueError, "unresolved"):
                gpu.job(self.lab, "Check", gpu.VERSION)
            executor.assert_not_called()
