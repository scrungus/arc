"""Build a comparison from redacted trial rows. Never read prompts or user profiles."""

import json
import sys
from collections import defaultdict

from .metrics import summary


def aggregate(trials):
    """Count failed attempts against each arm and include B failures in B+C."""
    groups = defaultdict(list)
    seen = set()
    owners = {}
    for trial in trials:
        key = trial["pair"], trial["arm"], trial["stage"]
        if key in seen or trial["stage"] not in ("A", "B", "C"):
            raise ValueError("Expected one row per arm, pair and stage")
        if type(trial["passed"]) is not bool or not trial["usage"]:
            raise ValueError("Each trial requires a verdict and metered usage")
        for turn in trial["usage"]:
            if owners.setdefault(turn["key"], key) != key:
                raise ValueError("Invocation attributed to multiple trials")
        seen.add(key)
        groups[key[1:]].append(trial)
    if any(stage == "C" and (arm, "B") not in groups for arm, stage in groups):
        raise ValueError("Missing B trial")
    for (arm, stage), items in list(groups.items()):
        if stage != "B":
            continue
        follow = {v["pair"]: v for v in groups.get((arm, "C"), [])}
        for row in items:
            later = follow.pop(row["pair"], None)
            if bool(later) != row["passed"]:
                raise ValueError("A follow-up must start from a verified B result")
            groups[arm, "B+C"].append(
                {
                    "passed": bool(later and later["passed"]),
                    "usage": row["usage"] + (later["usage"] if later else []),
                }
            )
        if follow:
            raise ValueError("Missing B trial")
    return groups


def report(trials, rates):
    results = {}
    for (arm, stage), rows in sorted(aggregate(trials).items()):
        receipts = [turn for row in rows for turn in row["usage"]]
        usage = summary(receipts, rates)
        n = sum(row["passed"] for row in rows)
        results[f"{arm}/{stage}"] = {
            **usage,
            "attempts": len(rows),
            "passed": n,
            "tokens_per_success": usage["tokens"] / n if n else None,
            "weighted_per_success": usage["weighted_credits"] / n
            if n and usage["weighted_credits"] is not None
            else None,
        }
    return results


if __name__ == "__main__":
    data = json.load(sys.stdin)
    print(json.dumps(report(data["trials"], data["rates"]), indent=2))
