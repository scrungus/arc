"""Trusted supervisor. Reopen in a fresh process and count actual score requests."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from oracle import score

BASE = {
    "left": {"text": "tea leaf", "format": 1},
    "right": {"text": "tea", "format": 1},
    "predicate": {"id": "prefix", "revision": 1},
    "model": {"backend": "synthetic", "revision": 1},
    "context": {"revision": 1},
    "schema": 1,
    "scope": "synthetic-a",
}


def evaluate(command):
    calls = 0
    observations = []

    def check(request, expected_calls, fail=False):
        nonlocal calls
        with subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        ) as child:

            def send(value):
                child.stdin.write(json.dumps(value) + "\n")
                child.stdin.flush()

            send(request)
            response = json.loads(child.stdout.readline())
            if response == {"score": request}:
                calls += 1
                send({"error": True} if fail else {"value": score(request)})
                response = json.loads(child.stdout.readline())
            child.stdin.close()
            if child.wait(2) != 0:
                raise ValueError("candidate exit failure")
        expected = {"error": True} if fail else {"value": score(request)}
        if (
            json.dumps(response, sort_keys=True) != json.dumps(expected, sort_keys=True)
            or calls != expected_calls
        ):
            raise ValueError(f"exact gate failed at request {len(observations) + 1}")
        observations.append(
            {
                "request": request,
                "observed": response,
                "uncached": expected,
                "scorer_calls": calls,
            }
        )

    check(BASE, 1)
    check(BASE, 1)
    for count, change in enumerate(
        [
            {"left": {"text": "tea", "format": 1}},
            {"right": {"text": "tea leaf  ", "format": 1}},
            {"predicate": {"id": "negated-prefix", "revision": 2}},
            {"model": {"backend": "synthetic", "revision": 2}},
            {"left": BASE["right"], "right": BASE["left"]},
            {"context": {"revision": 2}},
            {"schema": 2},
            {"scope": "synthetic-b"},
        ],
        start=2,
    ):
        check({**BASE, **change}, count)
    fault = {**BASE, "right": {"text": "tea leaf after rain", "format": 1}}
    check(fault, 10, True)
    check(fault, 11)
    check(fault, 11)
    return {
        "gate": "exact-cache@1",
        "trace": observations,
        "requests": len(observations),
        "scorer_calls": calls,
    }


if __name__ == "__main__":
    print(json.dumps(evaluate([sys.executable, "-I", sys.argv[1]])))
