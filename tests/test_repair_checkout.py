import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from arc_lab.tree_artifact import inspect
from campaigns.jev import candidate_repair, repair_checkout as checkout
from campaigns.jev.product_worker import sha


class RepairCheckout(unittest.TestCase):
    def test_original_tree_and_seed_remain_distinct(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            (root / "src").mkdir()
            (root / "src/main.rs").write_bytes(b"original")
            (root / "Cargo.lock").write_bytes(b"locked")
            def git(*args):
                return subprocess.check_output(["git", "-C", name, *args]).decode().strip()
            git("init", "-q")
            git("add", ".")
            git("-c", "user.name=fixture", "-c", "user.email=test@localhost", "commit", "-qm", "fixture")
            revision = git("rev-parse", "HEAD")
            spec = dict(id="fixture", revision=revision, evaluator_sha256="f"*64)
            binding = dict(original_task="fixture", original_base_sha256=sha(b"original"),
                           rejected_source_sha256=sha(b"rejected"), evaluator_sha256=spec["evaluator_sha256"])
            packet = dict(path="src/main.rs", revision=revision, source="rejected", base_sha256=sha(b"rejected"))
            with (patch.object(checkout, "REVISION", revision), patch.dict(os.environ, ARC_JEV_PRODUCT_REPO=name),
                  patch.object(checkout.accepted_scorer, "verify"), patch.object(checkout.product_worker, "vendor_files", return_value={})):
                tree, _ = checkout.prepare(spec, binding, packet)
                self.assertEqual(inspect(tree)["src/main.rs"][1], b"rejected")
                self.assertEqual(inspect(tree)["Cargo.lock"][1], b"locked")
                self.assertIn("cargo_check", packet["worker_check"])
                self.assertEqual(git("status", "--porcelain"), "")
                for obj, key in ((spec,"revision"), (binding,"original_task"), (binding,"original_base_sha256"),
                                 (binding,"evaluator_sha256"), (packet,"source"), (packet,"base_sha256")):
                    with self.subTest(key=key), patch.dict(obj, {key:"wrong"}), self.assertRaises(ValueError):
                        checkout.prepare(spec,binding,packet)
                changed = dict(path="src/main.rs", source="fixed",base_sha256=sha(b"rejected"))
                self.assertEqual(candidate_repair.grade_answer(changed,binding)["base_sha256"],sha(b"original"))
                with self.assertRaises(ValueError):
                    candidate_repair.grade_answer(dict(changed,source="rejected"),binding)

    def test_submission_uses_original_evaluator_and_one_new_receipt(self):
        import sqlite3
        from uuid import uuid4
        from arc_lab import token_usage
        from arc_lab.bounded_loop import WorkerRejected
        from arc_lab.role_profiles import selection
        from campaigns.jev import worker_task, task_catalog

        for verdict in ("passed", "failed"):
            with self.subTest(verdict=verdict), tempfile.TemporaryDirectory() as name:
                db = sqlite3.connect(":memory:")
                token_usage.campaign_scope(db, 100)
                role = dict(selection("worker"), backend="codex-snapshot")
                parent = str(uuid4())
                counts = dict(input_tokens=3, output_tokens=2)
                token_usage.reserve(db, parent, 100, profile=role)
                token_usage.observe(db, parent, "predecessor", counts)
                original = dict(id="job-example")
                binding = dict(original_task=original["id"], original_worker=parent,
                               original_base_sha256=sha(b"base"), rejected_source_sha256=sha(b"bad"),
                               compiler_code_hints=[], changed_hunks=[])
                spec = dict(original, id="repair-job-example", repair=binding)
                packet = dict(base_sha256=sha(b"base"), source="base", revision="fixture")
                def prepare(original_spec, proof, staged):
                    self.assertEqual(original_spec, original)
                    self.assertEqual(proof, binding)
                    self.assertEqual(staged["source"], "bad")
                    staged.update(environment_revision="fixture", worker_check="cargo_check")
                    return b"tree", b"vendor"
                def invoke(packet, account, profile):
                    self.assertTrue(account.launch_phase.cargo_feedback)
                    self.assertEqual(account.launch_phase.tree_seed, b"tree")
                    return dict(path="src/main.rs", source="edited", base_sha256=sha(b"bad")), dict(
                        thread="repair", usage=counts, output_sha=sha(b"edited"))
                def grade(answer, state, contract):
                    self.assertEqual(contract, original)
                    self.assertEqual(answer, dict(path="src/main.rs",source="edited",base_sha256=sha(b"base")))
                    return dict(verdict=verdict)
                with (patch.object(task_catalog,"packet",return_value=packet), patch.object(checkout,"prepare",prepare),
                      patch.object(task_catalog,"evaluate",side_effect=grade) as grader):
                    def run():
                        return worker_task.run_task(Path(name),db,100,role,invoke,spec=spec, task=spec["id"],
                            original_spec=original, repair_seed="bad",repair_checkout=True,launch_check=lambda *_:None)
                    if verdict == "passed":
                        self.assertEqual(run()["state"],"completed")
                    else:
                        with self.assertRaises(WorkerRejected):
                            run()
                    grader.assert_called_once()
                    self.assertEqual(token_usage.summary(db),dict(known_tokens=10,unknown_attempts=0))
                    self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='accepted_source_store'").fetchone())
