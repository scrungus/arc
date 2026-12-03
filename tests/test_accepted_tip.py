import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest

from arc_lab.accepted_tip import AcceptedTip


class Progression(unittest.TestCase):
    def test_parallel_progression_and_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "fixture"
            subprocess.run(["git", "init", "-q", str(source)], check=True)
            def git(*args):
                return subprocess.check_output(["git", "-C", str(source), *args]).decode().strip()
            for path in ("a.rs", "b.rs"):
                (source/path).write_text("fn main() {}\n")
            git("add", ".")
            git("-c","user.name=test","-c","user.email=test@localhost","commit","-qm","pinned")
            pin = git("rev-parse","HEAD")
            root = Path(tmp)/"campaign"
            store = AcceptedTip(root,source,pin)
            evaluator = hashlib.sha256(b"synthetic exact source comparison v1").hexdigest()
            def admit(job, resolves=None):
                return store.admit(job, ["a.rs","b.rs"], evaluator, resolves)
            calls = []
            def assess(expected):
                def grade(oid, policy):
                    self.assertEqual(policy,evaluator)
                    calls.append(oid)
                    actual = {name:store.git("show",oid+":"+name) for name in expected}
                    return actual == expected, hashlib.sha256(repr(actual).encode()).hexdigest()
                return grade
            first = {"a.rs": b"fn main() { let _a = 1; }\n"}
            second = {"b.rs": b"fn main() { let _b = 2; }\n"}
            overlap = {"a.rs": b"fn main() { let _a = 3; }\n"}
            for name in ("a","b","c"):
                self.assertEqual(admit(name)["base"],pin)
            store.checkout("a",Path(tmp)/"worker-a")
            store.checkout("b",Path(tmp)/"worker-b")
            (Path(tmp)/"worker-a/a.rs").write_bytes(first["a.rs"])
            self.assertEqual((Path(tmp)/"worker-b/a.rs").read_text(),"fn main() {}\n")
            self.assertFalse((Path(tmp)/"worker-b/.git").exists())
            with self.assertRaises(ValueError):
                store.finish("b",{"other.rs":b"outside policy"},None)
            one = store.finish("a",first,assess(first))
            self.assertEqual(admit("fresh")["base"],one["candidate"])
            two = store.finish("b",second,assess(first|second))
            self.assertEqual(two["parent"],one["candidate"])
            conflict = store.finish("c",overlap,None)
            self.assertEqual(conflict["state"],"conflict")
            self.assertEqual(store.tip(),two["candidate"])
            admit("resolution","c")
            # Simulate exit after journaling a passed evaluation, before ref update.
            store.reconcile = lambda: None
            result = store.finish("resolution",overlap,assess(overlap|second))
            self.assertEqual(result["state"],"publishing")
            store.db.close()
            store = AcceptedTip(root,source,pin)
            self.assertEqual(store.finish("resolution",overlap,None)["state"],"accepted")
            tip = store.tip()
            self.assertEqual(tip,result["candidate"])
            self.assertEqual(len(calls),3)
            admit("rejection")
            self.assertEqual(store.finish("rejection",first,assess(overlap))["state"],"rejected")
            self.assertEqual(store.tip(),tip)
            admit("interrupted-grade")
            def crash(commit, policy):
                raise RuntimeError("grader terminated")
            with self.assertRaises(RuntimeError):
                store.finish("interrupted-grade",first,crash)
            self.assertEqual(store.finish("interrupted-grade",first,None)["state"], "grading")
            self.assertEqual(store.tip(),tip)
            self.assertEqual(git("rev-parse","HEAD"),pin)
            store.db.close()
