import unittest
from campaigns.jev.commission import scan_design, scan_metrics


class Scan(unittest.TestCase):
    def test_sampling_ties_and_denominators(self):
        docs = [(i, "same text") for i in range(40)]
        qs = {i: "same" for i in range(10)}
        gold = {q: {q, q + 1} for q in qs}
        pools = scan_design(docs, qs, gold)
        self.assertEqual(pools, scan_design(docs[::-1], qs, gold))
        row = dict(
            model="winnow:e4b",
            state_truncated=False,
            usage={"input_tokens": 4},
            answers={"r": {"probabilities": {"yes": 0.5}}},
        )
        rows = [row] * 144
        metrics = scan_metrics(pools, rows)
        self.assertEqual(metrics["3"]["coverage"], 1)
        self.assertEqual(metrics["24"]["recall_all"], 0.5)
        self.assertEqual(metrics["24"]["recall_pool"], 1)
        with self.assertRaises(ValueError):
            scan_metrics(pools, rows[:-1])
        with self.assertRaises(ValueError):
            scan_metrics(pools, [{**row, "state_truncated": True}] + rows[1:])
