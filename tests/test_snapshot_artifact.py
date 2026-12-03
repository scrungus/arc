import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from arc_lab.snapshot_artifact import candidate
from arc_lab.source_edits import Rejected


class SnapshotTests(unittest.TestCase):
    def test_stopped_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            tool = Path(tmp) / "collector"
            subprocess.run(["cc", "-Wall", "-Wextra", "-Werror", "runner/collect-one.c",
                            "-o", tool], check=True)
            root = Path(tmp) / "snapshot"
            root.mkdir()
            (root / "src").mkdir()
            file = root / "src/main.rs"
            def read():
                return subprocess.run([tool, root, "src/main.rs"], capture_output=True)
            file.write_bytes(b"after\n")
            self.assertEqual(read().stdout, b"after\n")
            for bad in (b"", b"a" * 32769, b"text\0"):
                file.write_bytes(bad)
                self.assertNotEqual(read().returncode, 0)
                self.assertEqual(read().stdout, b"")
            file.write_bytes(b"after\n")
            outside = Path(tmp) / "other"
            os.link(file, outside)
            self.assertNotEqual(read().returncode, 0)
            file.unlink()
            file.symlink_to(outside)
            self.assertNotEqual(read().returncode, 0)
            file.unlink()
            file.write_bytes(b"ok")
            (root / "extra").mkdir()
            self.assertEqual(read().stderr, b"unexpected_path\n")

    def test_candidate_from_fixed_base(self):
        base = b"before\n"
        sha = hashlib.sha256(base).hexdigest()
        self.assertEqual(candidate("src/main.rs", base, sha, b"after\n")["source"], "after\n")
        for digest, data in ((sha, base), ("0"*64, b"after"), (sha, b"\xff")):
            with self.assertRaises(Rejected):
                candidate("src/main.rs", base, digest, data)
