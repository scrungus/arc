import sqlite3
import unittest

from arc_lab import worker_environment as env


class Environment(unittest.TestCase):
    def test_operator_activation_and_admission_pins(self):
        db = sqlite3.connect(":memory:")
        before, after, alternate, evidence = map(env.digest, ("v1","v2","alternative","validation"))
        env.initialize(db,before)
        prop = env.propose(db,before,after,"Use tested toolchain")
        stale = env.propose(db,before,alternate,"Alternative toolchain")
        self.assertEqual(env.bind(db,"first"),before)
        with self.assertRaises(ValueError):
            env.decide(db,prop,"approved",evidence,"reviewed",{})
        env.decide(db,prop,"approved",evidence,"reviewed",{after:evidence})
        env.decide(db,prop,"approved",evidence,"reviewed",{})
        with self.assertRaises(ValueError):
            env.decide(db,stale,"approved",evidence,"reviewed",{alternate:evidence})
        env.decide(db,stale,"rejected",evidence,"stale",{})
        self.assertEqual(env.bind(db,"first"),before)
        self.assertEqual(env.bind(db,"second"),after)
        db.close()

    def test_untrusted_or_stale_smoke_is_refused(self):
        import json
        from campaigns.jev.environment_review import verify_smoke
        proof=dict(revision="1"*64,nonce="fresh",accepted_commit="2"*40,evaluation="3"*64)
        good="ARC_SMOKE "+json.dumps(proof)
        for output in ("",good+"\n"+good,good.replace("fresh","old"),
                       good.replace("1"*64,"9"*64),good.replace("3"*64,"PASS")):
            with self.assertRaises(ValueError):
                verify_smoke(output,proof["revision"],"4"*40,"fresh")
