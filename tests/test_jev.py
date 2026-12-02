import os
from pathlib import Path
import sys
import tempfile
import unittest
from campaigns.jev import candidate, evaluate


class ExactCache(unittest.TestCase):
    def trial(self, mutant=None):
        source = Path(candidate.__file__).read_text()
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "candidate.py"
            path.write_text(mutant(source) if mutant else source)
            orig = os.getcwd()
            try:
                os.chdir(work)
                return evaluate.evaluate([sys.executable, "-I", str(path)])
            finally:
                os.chdir(orig)

    def test_equivalence(self):
        self.assertEqual(self.trial()["scorer_calls"], 11)

    def test_dropped_context(self):
        with self.assertRaisesRegex(ValueError, "exact gate"):
            self.trial(
                lambda s: s.replace(
                    "identity = key(request)",
                    'identity = key({**request,"context": None})',
                )
            )

    def test_false_miss(self):
        with self.assertRaisesRegex(ValueError, "exact gate"):
            self.trial(
                lambda s: s.replace(
                    "if row is None:", "if row is None or not row[0]:"
                ).replace(
                    "INSERT INTO relations VALUES",
                    "INSERT OR REPLACE INTO relations VALUES",
                )
            )

    def test_error_as_false(self):
        with self.assertRaisesRegex(ValueError, "exact gate"):
            self.trial(
                lambda s: s.replace('send({"error": True})', 'send({"value": False})')
            )

    def test_concurrent_miss_coalesces(self):
        import subprocess
        import json

        with tempfile.TemporaryDirectory() as root:
            command = [sys.executable, "-I", candidate.__file__]
            with (
                subprocess.Popen(
                    command,
                    cwd=root,
                    text=True,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                ) as a,
                subprocess.Popen(
                    command,
                    cwd=root,
                    text=True,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                ) as b,
            ):
                line = json.dumps(evaluate.BASE) + "\n"
                a.stdin.write(line)
                a.stdin.flush()
                self.assertEqual(
                    json.loads(a.stdout.readline()), {"score": evaluate.BASE}
                )
                b.stdin.write(line)
                b.stdin.flush()
                out, _ = a.communicate('{"value": false}\n', timeout=3)
                self.assertEqual(json.loads(out), {"value": False})
                out, _ = b.communicate(timeout=3)
                self.assertEqual(json.loads(out), {"value": False})
                self.assertEqual((a.returncode, b.returncode), (0, 0))

    def test_gpu_failure_is_charged(self):
        from arc_lab.core import Lab
        from campaigns.jev.gpu import profile

        with tempfile.TemporaryDirectory() as root:
            lab = Lab(root)
            lab.db.execute("CREATE TABLE jev_pilot(state TEXT,evidence TEXT)")
            lab.db.execute("INSERT INTO jev_pilot VALUES('completed','cpu')")
            lab.db.execute(
                "CREATE TABLE jev_gpu(id INTEGER PRIMARY KEY,contract TEXT,state TEXT,evidence TEXT)"
            )
            lab.db.execute(
                "INSERT INTO jev_gpu VALUES(1,'previous','failed','failure-a')"
            )
            for call in [
                lambda: profile.setup(lab, 1, Path(root)),
                lambda: profile.retry(lab, 1, Path(root), "failure-b"),
            ]:
                with self.assertRaises(ValueError):
                    call()
            self.assertEqual(
                tuple(lab.db.execute("SELECT state,evidence FROM jev_gpu").fetchone()),
                ("failed", "failure-a"),
            )
