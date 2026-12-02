import json
from pathlib import Path
import re
import socket
import subprocess
import tempfile
import time
import unittest
import urllib.error
import urllib.request

from arc_lab.core import Lab
from arc_lab.executor import evaluate, validate_image

ROOT = Path(__file__).resolve().parents[1]


class Extra(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.l = Lab(self.tmp.name)
        self.addCleanup(self.l.db.close)
        self.c = self.l.create(b"# Example CPU question", "count")
        self.l.configure(self.c, "count", 2, "local")
        self.l.action(self.c, "approve", self.l.verify(self.c))

    def test_steering_scheduler_replay(self):
        self.l.prioritize(self.c, "constant")
        self.l.action(self.c, "start")
        self.l.schedule_once()
        r = self.l.report(self.c)
        self.assertEqual(r["jobs"][0]["reason"], "rejected")
        self.l.action(self.c, "steer", "pause for review")
        self.l.schedule_once()
        self.assertEqual(len(self.l.report(self.c)["jobs"]), 1)
        self.l.action(self.c, "resume")
        self.l.action(self.c, "start")
        self.l.schedule_once()
        self.l.schedule_once()
        r = self.l.report(self.c)
        self.assertEqual(r["state"], "completed")
        item = r["evidence"][r["jobs"][1]["artifact"]]
        self.assertEqual(len(item["confirmation"]["index"]), 3)
        repo = self.l.home / "workspaces" / self.c
        plan = json.loads(
            subprocess.check_output(
                [
                    "git",
                    "-C",
                    str(repo),
                    "show",
                    item["candidate_commit"] + ":plan.json",
                ]
            )
        )
        self.assertEqual(plan, item["plan"])
        replay, _ = evaluate(ROOT / "arc_lab/evaluator.py", plan, 4)
        self.assertEqual(
            [x["inspections"] for x in replay["index"]],
            [x["inspections"] for x in item["raw"]["index"]],
        )

    def test_no_image_pull_or_unconfined_fallback(self):
        with self.assertRaises(ValueError):
            validate_image("python:latest")
        from unittest.mock import patch

        image = "arc-test@sha256:" + "1" * 64
        with patch(
            "arc_lab.executor.subprocess.run", side_effect=FileNotFoundError
        ) as run:
            with self.assertRaises(FileNotFoundError):
                evaluate(ROOT / "arc_lab/evaluator.py", {}, 4, image)
            args = run.call_args.args[0]
            for flag in (
                "--pull=never",
                "--network=none",
                "--read-only",
                "--cap-drop=ALL",
                "--user=65534:65534",
            ):
                self.assertIn(flag, args)
            self.assertEqual(run.call_count, 1)

    def test_dashboard_steering(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        p = subprocess.Popen(
            [
                str(ROOT / "arc"),
                "--home",
                self.tmp.name,
                "dashboard",
                "--port",
                str(port),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        def finish():
            p.terminate()
            p.wait(timeout=3)

        self.addCleanup(finish)
        origin = f"http://127.0.0.1:{port}"
        for _ in range(60):
            try:
                with urllib.request.urlopen(origin + "/" + self.c, timeout=1) as f:
                    page = f.read().decode()
                break
            except urllib.error.URLError:
                time.sleep(0.05)
        else:
            self.fail("dashboard unavailable")
        token = re.search('name="csrf" value="([0-9a-f]+)"', page)[1]
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(origin + "/" + self.c, data=b"action=pause")
        req = urllib.request.Request(
            origin + "/" + self.c,
            data=f"action=pause&csrf={token}".encode(),
            headers={"Origin": origin},
        )
        with urllib.request.urlopen(req, timeout=2) as f:
            self.assertEqual(f.status, 200)
        self.assertEqual(self.l.campaign(self.c)["state"], "paused")
