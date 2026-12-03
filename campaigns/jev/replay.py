"""Read-only evidence verification. No workers, inference, or file exports."""

import argparse
import hashlib
import json
from pathlib import Path
import sqlite3
from oracle import score


def verify(database, evidence):
    with sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True) as db:

        def blob(key):
            value = db.execute(
                "SELECT data FROM blobs WHERE hash=?", (key,)
            ).fetchone()[0]
            if hashlib.sha256(value).hexdigest() != key:
                raise ValueError("blob digest mismatch")
            return value

        record = json.loads(blob(evidence))
        manifest = json.loads(blob(record["manifest"]))
        blob(manifest["brief_sha256"])
        for name, pin in manifest["authority"].items():
            if (
                name not in {"oracle.py", "evaluate.py", "candidate.py", "profile.py"}
                or hashlib.sha256(
                    Path(__file__).with_name(name).read_bytes()
                ).hexdigest()
                != pin
            ):
                raise ValueError("checkout differs from recorded experiment")
        cache = sqlite3.connect(":memory:")
        try:
            cache.deserialize(blob(record["database"]))
            entries = cache.execute("SELECT count(*) FROM relations").fetchone()[0]
        finally:
            cache.close()
        trace = record["result"]["trace"]
        calls = [r["scorer_calls"] for r in trace]
        if calls != [1, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 11] or entries != 10:
            raise ValueError("trace mismatch")
        for i, r in enumerate(trace):
            expected = {"error": True} if i == 10 else {"value": score(r["request"])}
            if json.dumps(expected) != json.dumps(r["observed"]):
                raise ValueError("oracle mismatch")
        return {
            "verified": True,
            "requests": len(trace),
            "entries": entries,
            "evidence": evidence,
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("database", type=Path)
    parser.add_argument("evidence")
    args = parser.parse_args()
    print(json.dumps(verify(args.database, args.evidence)))
