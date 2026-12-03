import unittest
from campaigns.jev.direction import winnow
from campaigns.jev.direction.fixture import cases


class Winnow(unittest.TestCase):
    def test_independent_gate_and_model_identity(self):
        rows = []
        for case in cases():
            label = case["gold"]
            rows.append(
                dict(
                    model=winnow.MODEL,
                    state_truncated=False,
                    usage={"input_tokens": 42},
                    answers={
                        "r": {
                            "choice": label,
                            "probabilities": {"yes": float(label == "yes")},
                        }
                    },
                    eval_duration=151,
                    load_duration=0,
                )
            )
        raw = {
            "rows": rows,
            "ps": [
                {
                    "digest": winnow.direction.WINNOW_MANIFEST,
                    "device": "cuda:0",
                    "size_vram": 100,
                }
            ],
        }
        result = winnow.evaluate(raw)
        self.assertTrue(result["pass"])
        self.assertEqual(result["reversed"]["wins"], 12)
        self.assertEqual(result["unrelated"]["median_margin"], 1)
        for key, value in [("model", "decima:small"), ("state_truncated", True)]:
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    winnow.evaluate(
                        {**raw, "rows": [{**rows[0], key: value}, *rows[1:]]}
                    )
        raw["ps"][0]["digest"] = "wrong"
        with self.assertRaises(ValueError):
            winnow.evaluate(raw)

        for row in rows:
            row["model"] = "laya:en"
        loaded = raw["ps"][0]
        loaded.update(
            digest=winnow.direction.LAYA_MANIFEST, details={"quantization_level": "F16"}
        )
        self.assertTrue(winnow.evaluate(raw, laya=True)["pass"])
        for key, bad in [
            ("details", {"quantization_level": "F32"}),
            ("digest", winnow.direction.WINNOW_MANIFEST),
            ("device", "cpu"),
        ]:
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    winnow.evaluate({**raw, "ps": [{**loaded, key: bad}]}, laya=True)
