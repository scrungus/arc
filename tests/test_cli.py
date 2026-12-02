import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]


class CLI(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = self.temp.name

    def arc(self, *args, ok=True):
        p = subprocess.run(
            [str(ROOT / "arc"), "--home", self.home, *map(str, args)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode == 0, ok, p.stderr)
        return p.stdout.strip()

    def test_campaigns(self):
        for task in ("lookup", "count", "signal"):
            c = self.arc("import", ROOT / "examples" / (task + ".md"))
            self.arc("validate", c, ok=False)
            self.arc("configure", c, "--task", task, "--trials", "2")
            self.arc("approve", c, self.arc("validate", c))
            self.arc("run", c, "--once")
            self.arc("pause", c)
            self.arc("submit", c, "constant", ok=False)
            self.arc("resume", c)
            r = json.loads(self.arc("run", c))
            self.assertEqual([j["reason"] for j in r["jobs"]], ["accepted", "rejected"])
            self.assertEqual(r["state"], "completed")
            self.assertEqual(r, json.loads(self.arc("report", c)))
            path = Path(self.home) / (c + ".zip")
            self.arc("export", c, "--output", path)
            with zipfile.ZipFile(path) as z:
                self.assertEqual(json.loads(z.read("report.json")), r)
                self.assertEqual(
                    z.read("brief.md"),
                    (ROOT / "examples" / (task + ".md")).read_bytes(),
                )
                extracted = Path(self.home) / c
                z.extractall(extracted)
                reply = subprocess.check_output(
                    [os.sys.executable, "-I", str(extracted / "replay.py")], text=True
                )
                self.assertIn("constant rejected verified", reply)

    def test_reapproval_budget_cancel(self):
        c = self.arc("import", ROOT / "examples/count.md")
        self.arc("configure", c, "--task", "count", "--trials", "2")
        h = self.arc("validate", c)
        self.arc("configure", c, "--task", "count", "--trials", "1")
        self.arc("approve", c, h, ok=False)
        self.arc("approve", c, self.arc("validate", c))
        j = self.arc("submit", c, "index")
        self.assertEqual(self.arc("submit", c, "index"), j)
        self.arc("cancel", j)
        self.arc("submit", c, "constant", ok=False)
        self.assertEqual(json.loads(self.arc("tick", j))["state"], "cancelled")
