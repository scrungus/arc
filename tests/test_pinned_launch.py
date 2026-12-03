import concurrent.futures
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from arc_lab import launcher, token_usage


class PinnedLaunch(unittest.TestCase):
    def test_missing_and_mismatch_before_reservation(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, HOME=tmp):
            db = sqlite3.connect(":memory:")
            token_usage.initialize(db)
            fake = Path(tmp, ".local/bin/codex")
            for name in ("missing", "mismatch"):
                if name == "mismatch":
                    fake.parent.mkdir(parents=True)
                    fake.write_text("#!/bin/sh\nexit 77\n")
                    fake.chmod(0o700)
                with self.assertRaises(subprocess.CalledProcessError):
                    launcher.preflight(db, name)
            self.assertEqual(db.execute("select phase from codex_launch_events").fetchall(),
                             [("failed_before_reservation",)] * 2)
            self.assertEqual(token_usage.summary(db)["unknown_attempts"], 0)

    def test_concurrent_checks_one_admission_and_ambiguous_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "campaign.db")
            with sqlite3.connect(path) as db:
                token_usage.initialize(db)
            barrier = threading.Barrier(2)
            def attempt(op):
                with sqlite3.connect(path) as db:
                    launcher.preflight(db, op)
                    barrier.wait(timeout=5)
                    try:
                        return token_usage.reserve(db, op, 100)
                    except RuntimeError:
                        return False
            with patch.object(launcher.subprocess, "run"), concurrent.futures.ThreadPoolExecutor(2) as pool:
                self.assertEqual(sorted(pool.map(attempt, ("a","b"))), [False, True])
            with sqlite3.connect(path) as db:
                op, = db.execute("select operation from codex_attempts").fetchone()
                def record(name, code):
                    launcher.phase(db, op, name, code)
                proc = launcher.execute([sys.executable,"-c","raise SystemExit(1)"], b"", record)
                self.assertEqual(proc.returncode, 1)
            with sqlite3.connect(path) as db:
                self.assertEqual([x[0] for x in db.execute(
                    "select phase from codex_launch_events where operation=? order by id",(op,))],
                    ["pinned_launcher_checked","launch_intent","wrapper_started","wrapper_exited"])
                self.assertEqual(token_usage.summary(db)["unknown_attempts"], 1)
                with self.assertRaises(RuntimeError):
                    token_usage.reserve(db,"retry",100)

    def test_exec_failure_separate(self):
        records = []
        with self.assertRaises(FileNotFoundError):
            launcher.execute(["/nonexistent-arc-wrapper"], b"", lambda *r: records.append(r))
        self.assertEqual([r[0] for r in records], ["launch_intent", "wrapper_exec_failed"])
