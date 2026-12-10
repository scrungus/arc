import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from arc_lab import planning_observer as observer
from arc_lab.core import Lab
from arc_lab.profiles import approve_version


class ObserverRegistration(unittest.TestCase):
    def test_reviewed_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lab = Lab(root / "state")
            self.addCleanup(lab.db.close)
            files = {}
            for name in observer.FILES:
                content = ("synthetic " + name).encode()
                (root / name).write_bytes(content)
                files[name] = observer.digest(content)
            spec = dict(observer.SPEC, files=files)
            proposal = root / "proposal.json"

            def submit(fields):
                raw = json.dumps(fields).encode()
                proposal.write_bytes(raw)
                return approve_version(lab, proposal, observer.digest(raw))

            with patch.object(observer, "FILES", files), patch.object(observer, "SPEC", spec):
                for field in ("campaign", "runner_sha256", "legacy_grade"):
                    with self.subTest(field=field), self.assertRaises(ValueError):
                        submit(dict(spec, **{field: "unreviewed"}))
                artifact = root / "terminal.json"
                original = artifact.read_bytes()
                artifact.write_bytes(b"other grade")
                with self.assertRaisesRegex(ValueError, "artifact mismatch"):
                    submit(spec)
                artifact.write_bytes(original)
                self.assertEqual(submit(spec)["version"], observer.VERSION)
                with self.assertRaisesRegex(ValueError, "already registered"):
                    submit(spec)
                with self.assertRaisesRegex(ValueError, "scope mismatch"):
                    observer.invoke(lab, "foreign", observer.VERSION, inspect_only=True)
                with patch.object(observer.runner, "run", return_value={"synthetic": True}) as run:
                    result = observer.invoke(lab, observer.CAMPAIGN, observer.VERSION, inspect_only=False)
                    self.assertEqual(result["observation"], {"synthetic": True})
                    run.assert_called_once_with((root / "observability_evaluator.py").read_bytes())
