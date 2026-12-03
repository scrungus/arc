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
            def grade_second(oid, policy):
                ancestor=store.git("rev-parse",oid+"^").decode().strip()
                return assess(second if ancestor==pin else first|second)(oid,policy)
            two = store.finish("b",second,grade_second)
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
            self.assertEqual(len(calls),4)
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

    def test_clean_merge_can_break_shared_invariant(self):
        with tempfile.TemporaryDirectory() as tmp:
            source=Path(tmp)/"fixture"
            subprocess.run(["git","init","-q",source],check=True)
            for key,value in (("deadline",100),("reserve",10)):
                (source/key).write_text(str(value))
            subprocess.run(["git","-C",source,"add","."],check=True)
            subprocess.run(["git","-C",source,"-c","user.name=Fixture","-c","user.email=f@localhost","commit","-qm","seed"],check=True)
            base=subprocess.check_output(["git","-C",source,"rev-parse","HEAD"]).decode().strip()
            store=AcceptedTip(Path(tmp)/"store",source,base)
            pin=hashlib.sha256(b"reserve <= deadline").hexdigest()
            store.admit("A",["reserve"],pin)
            store.admit("B",["deadline"],pin)
            checks=[]
            def grade(oid,evaluator):
                self.assertEqual(evaluator,pin)
                values=tuple(int(store.git("show",oid+":"+name)) for name in ("deadline","reserve"))
                checks.append(values)
                return values[1]<=values[0],hashlib.sha256(repr(values).encode()).hexdigest()
            a=store.finish("A",{"reserve":b"20"},grade)
            b=store.finish("B",{"deadline":b"15"},grade)
            self.assertEqual(checks,[(100,20),(15,10),(15,20)])
            self.assertEqual(b["original_grade"]["passed"],1)
            self.assertEqual(b["state"],"rejected")
            self.assertNotEqual(b["receipt"],b["original_grade"]["receipt"])
            self.assertEqual(store.tip(),a["candidate"])
            self.assertEqual(store.finish("B",{"deadline":b"15"},None),b)
            store.db.close()
