"""Check the EXP-09 score and accepted-ref guard without requiring PyTorch."""

import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from arc_lab.core import Lab, pack
from arc_lab.dendrite import EVALUATOR, promote, summarize


class Exp09Tests(unittest.TestCase):
    def test_score_uses_late_probes_and_real_versus_shuffled_messages(self):
        early = {"connected": 8., "isolated": 8., "shuffled": 8., "monolith": 8.}
        late = {"connected": 1., "isolated": 2., "shuffled": 3., "monolith": 4.}
        probes = [[early] * 3, [early] * 3, [late] * 3, [late] * 3]
        config = {"n_steps": 15, "probe_every": 4, "probe_n": 1}
        score = summarize(probes, config)
        self.assertEqual(score["communication_gain"], 1.)
        self.assertEqual(score["message_gain"], 2.)
        with self.assertRaisesRegex(ValueError, "incomplete probe checkpoint"):
            summarize(probes[:-1] + [[late]], config)

    def test_promotion_requires_fresh_evidence_and_baseline_ref(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()

            def git(*args):
                return subprocess.check_output(
                    ["git", "-C", str(repo), "-c", "user.name=ARC Test", "-c",
                     "user.email=arc@example.test", *args], stderr=subprocess.PIPE, text=True,
                ).strip()

            git("init", "-b", "main")
            git("commit", "--allow-empty", "-m", "baseline")
            baseline = git("rev-parse", "HEAD")
            git("branch", "arc/accepted")
            git("commit", "--allow-empty", "-m", "candidate")
            candidate = git("rev-parse", "HEAD")
            lab = Lab(root / "state")
            self.addCleanup(lab.db.close)

            def evidence(seeds):
                report = {
                    "evaluator": EVALUATOR, "profile": "baseline",
                    "verdict": "measurement_only", "baseline_commit": baseline,
                    "candidate_commit": candidate, "evaluator_source": {"worker": "fixture"},
                    "candidate": [
                        {"config": {"seed": seed, "coupling": coupling},
                         "metrics": {"communication_gain": coupling, "message_gain": coupling}}
                        for coupling in (1., 0.) for seed in seeds
                    ],
                    "paired_deltas": [
                        {"coupling": 1., "connected_improvement": 1.,
                         "communication_gain_change": 1.} for seed in seeds
                    ],
                }
                return lab.blob(pack(report).encode())

            args = SimpleNamespace(
                repo=repo, branch="arc/accepted", evidence=evidence([0, 1, 2]),
                development_evidence=evidence([0, 1, 2]), min_gain=0.1, null_tolerance=0.1,
            )
            with self.assertRaisesRegex(ValueError, "fresh seeds"):
                promote(lab, args)
            self.assertEqual(git("rev-parse", "arc/accepted"), baseline)

            args.evidence = evidence([3, 4, 5])
            self.assertEqual(promote(lab, args)["candidate_commit"], candidate)
            self.assertEqual(git("rev-parse", "arc/accepted"), candidate)
            with self.assertRaises(subprocess.CalledProcessError):
                promote(lab, args)
