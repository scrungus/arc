import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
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
