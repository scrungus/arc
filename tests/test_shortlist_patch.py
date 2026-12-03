from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from campaigns.jev import shortlist_patch as task
from campaigns.jev.worker_task import run_task


class Shortlist(unittest.TestCase):
    def test_artifact_scope_and_negative_control(self):
        wrong = "SELECT doc_id FROM candidates ORDER BY lexical_score ASC, doc_id ASC LIMIT :budget;"
        answer = dict(path=task.PATH, base_sha256=task.BASE, replacement=wrong)
        with TemporaryDirectory() as tmp:
            state = Path(tmp)
            for change in [dict(path="../oracle.py"), dict(base_sha256="stale"),
                           dict(replacement=wrong + " DROP TABLE candidates;"), dict(extra="x")]:
                with self.assertRaises(ValueError):
                    task.evaluate(dict(answer, **change), state)
            self.assertFalse((state / "candidate.patch").exists())
            self.assertEqual(task.evaluate(answer, state)["verdict"], "failed")

    def test_changed_evaluator_denied_before_admission(self):
        with patch.object(task, "__file__", __file__), self.assertRaisesRegex(ValueError, "evaluator changed"):
            run_task(None, None, None, None, None, task="shortlist-patch")
