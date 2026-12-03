from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from campaigns.jev import product_worker as worker, worker_task


class ProductPolicy(unittest.TestCase):
    def test_scope_before_build(self):
        data = {worker.PATH: worker.ANCHOR.encode()}
        good = dict(path=worker.PATH, base_sha256=worker.sha(data[worker.PATH]), guard='if std::env::args().count() != 2 { return Err("usage".into()); }')
        with tempfile.TemporaryDirectory() as tmp, patch.object(worker, "sources", return_value=data), patch.object(worker, "check") as build:
            for change in [dict(path="../src/main.rs"), dict(path="src/tests.rs"), dict(path="Cargo.lock"), dict(base_sha256="stale"), dict(guard="std::process::exit(0);"), dict(evaluator="pass")]:
                with self.assertRaises(ValueError):
                    worker.evaluate(dict(good, **change), Path(tmp))
            self.assertFalse((Path(tmp) / "candidate.patch").exists())
            build.assert_not_called()

    def test_evaluator_pin_before_session(self):
        with patch.object(worker, "__file__", __file__), self.assertRaisesRegex(ValueError, "evaluator changed"):
            worker_task.run_task(None, None, None, None, None, task="jev-cli-arity")
