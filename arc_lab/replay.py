"""Run from an extracted, trusted ARC bundle: python3 -I replay.py."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys


def replay(root):
    report = json.loads((root / "report.json").read_text())
    if hashlib.sha256((root / "brief.md").read_bytes()).hexdigest() != report["brief"]:
        raise ValueError("brief checksum mismatch")
    evaluator = root / "evaluator.py"
    if (
        hashlib.sha256(evaluator.read_bytes()).hexdigest()
        != report["manifest"]["evaluator"]
    ):
        raise ValueError("evaluator checksum mismatch")
    for j in report["jobs"]:
        h = j["artifact"]
        if h is None:
            continue
        raw = (root / "evidence" / (h + ".json")).read_bytes()
        if hashlib.sha256(raw).hexdigest() != h:
            raise ValueError("evidence checksum mismatch")
        entry = json.loads(raw)
        for key in ("raw", "confirmation"):
            original = entry.get(key)
            if not original:
                continue
            plan = {**entry["plan"], "seeds": [r["seed"] for r in original["scan"]]}
            replayed = json.loads(
                subprocess.check_output(
                    [sys.executable, "-I", "-B", str(evaluator)],
                    input=json.dumps(plan),
                    text=True,
                    timeout=4,
                    env={},
                )
            )
            for method in original:
                for a, b in zip(original[method], replayed[method], strict=True):
                    if {k: v for k, v in a.items() if k != "elapsed_ns"} != {
                        k: v for k, v in b.items() if k != "elapsed_ns"
                    }:
                        raise ValueError("measurement mismatch")
        print(j["method"], j["reason"], "verified")


if __name__ == "__main__":
    replay(Path(__file__).resolve().parent)
