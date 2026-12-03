import tempfile
import unittest
from campaigns.jev.direction.replay import measure, summarize


class CacheLatency(unittest.TestCase):
    def test_replay_and_negative_control(self):
        def answer(case):
            return dict(load_duration=0, eval_duration=1, answers={"r": case["state"]})

        with tempfile.TemporaryDirectory() as root:
            raw = measure(answer, lambda case: case["relation"], "test", root)
        result = summarize(raw)
        self.assertEqual(result["overlap_cache"]["inferences"], 30)
        self.assertEqual(result["unique_cache"]["hits"], 0)
        raw["scenarios"]["overlap"][0]["cache"]["answers"].reverse()
        with self.assertRaises(ValueError):
            summarize(raw)
