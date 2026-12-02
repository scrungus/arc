import unittest
from campaigns.jev.direction.fixture import cases, score


class Direction(unittest.TestCase):
    def test_predeclared_gate(self):
        data = list(cases())
        self.assertEqual(len(set(c["state"] for c in data)), 36)
        for policy, want in [
            (lambda c: c["gold"], 36),
            (lambda c: "yes", 12),
            (lambda c: "no", 24),
        ]:
            result = score([{"answers": {"r": {"choice": policy(c)}}} for c in data])
            self.assertEqual(result["correct"], want)
            self.assertEqual(result["pass"], want == 36)
