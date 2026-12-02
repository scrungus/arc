import unittest
from campaigns.jev.typed.trial import valid, REL


class TypedEligibility(unittest.TestCase):
    def test_full_input_only(self):
        q = {"relation": REL}
        body = {
            "done_reason": "decide",
            "state_truncated": False,
            "answers": {
                "relation": {
                    "type": "choice",
                    "choice": "no",
                    "probabilities": {"yes": 0.2, "no": 0.8},
                }
            },
        }
        self.assertTrue(valid({"status": 200, "body": body}, q))
        self.assertFalse(
            valid({"status": 200, "body": {**body, "state_truncated": True}}, q)
        )
        self.assertFalse(valid({"status": 422, "body": body}, q))
        self.assertFalse(
            valid(
                {
                    "status": 200,
                    "body": {k: v for k, v in body.items() if k != "state_truncated"},
                },
                q,
            )
        )
