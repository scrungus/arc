"""Fixed local HTTP experiment, run only in the private network namespace."""

import concurrent.futures
from http.client import HTTPConnection
import json
import math
import os
import subprocess
import time
from pathlib import Path

MODEL = "decima:small"
REL = {
    "type": "choice",
    "instructions": "Does LEFT contain RIGHT as a physical item? Use the stated facts.",
    "criteria": {"yes": "LEFT contains RIGHT", "no": "LEFT does not contain RIGHT"},
}
COLOR = {
    "type": "choice",
    "instructions": "What color is the box?",
    "criteria": {"blue": "blue", "red": "red"},
}
QUESTIONS = {"relation": REL, "color": COLOR}
FACTS = "A blue box contains a coin. A pen sits outside it. "
CASES = [
    (FACTS + "LEFT: box. RIGHT: coin.", "yes"),
    (FACTS + "LEFT: coin. RIGHT: box.", "no"),
    (FACTS + "LEFT: box. RIGHT: pen.", "no"),
]
TOL = 0.0001


def http(path, payload=None):
    c = HTTPConnection("127.0.0.1", 11435, timeout=35)
    try:
        c.request(
            "POST" if payload is not None else "GET",
            path,
            json.dumps(payload) if payload is not None else None,
            {"Content-Type": "application/json"},
        )
        r = c.getresponse()
        return {"status": r.status, "body": json.loads(r.read(262144))}
    finally:
        c.close()


def decide(state, questions):
    return http(
        "/api/decide",
        {"model": MODEL, "state": state, "questions": questions, "keep_alive": "3m"},
    )


def valid(r, qs):
    if r["status"] != 200:
        return False
    b = r["body"]
    if (
        b.get("done_reason") != "decide"
        or b.get("state_truncated") is not False
        or set(b.get("answers", {})) != set(qs)
    ):
        return False
    for key, q in qs.items():
        a = b["answers"][key]
        p = a.get("probabilities", {})
        if (
            a.get("type") != "choice"
            or a.get("choice") not in q["criteria"]
            or set(p) != set(q["criteria"])
        ):
            return False
        if not all(
            type(v) in (float, int) and math.isfinite(v) and 0 <= v <= 1
            for v in p.values()
        ):
            return False
    return True


def compare(first, second, key):
    a, b = [r["body"]["answers"][key] for r in (first, second)]
    return {
        "choice_equal": a["choice"] == b["choice"],
        "max_delta": max(
            abs(v - b["probabilities"][k]) for k, v in a["probabilities"].items()
        ),
    }


def run():
    if {name for _, name in __import__("socket").if_nameindex()} != {"lo"}:
        raise RuntimeError("namespace is not loopback-only")
    log = Path("/tmp/daemon.log")
    with log.open("wb") as stream:
        server = subprocess.Popen(
            ["/opt/runtime/bin/ollaya", "serve"], stdout=stream, stderr=stream
        )
    try:
        for _ in range(100):
            try:
                if http("/api/version")["status"] == 200:
                    break
            except OSError:
                pass
            if server.poll() is not None:
                raise RuntimeError("daemon startup: " + log.read_text()[-800:])
            time.sleep(0.1)
        else:
            raise RuntimeError("daemon deadline")
        rows = []
        for state, label in CASES:
            singles = {k: decide(state, {k: q}) for k, q in QUESTIONS.items()}
            group = decide(state, QUESTIONS)
            if not valid(group, QUESTIONS) or not all(
                valid(v, {k: QUESTIONS[k]}) for k, v in singles.items()
            ):
                raise RuntimeError("invalid short response: " + str(group)[:1400])
            rows.append(
                {
                    "state": state,
                    "expected": {"relation": label, "color": "blue"},
                    "single": singles,
                    "group": group,
                    "drift": {k: compare(v, group, k) for k, v in singles.items()},
                }
            )
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            repeats = list(
                pool.map(lambda pair: decide(pair[0], {"relation": REL}), CASES[:2])
            )
        if not all(valid(r, {"relation": REL}) for r in repeats):
            raise RuntimeError("invalid concurrent reply")
        long = decide("blue box " * 1500, {"relation": REL})
        error = decide("blue box", {"bad": {"type": "invalid"}})
        if valid(long, {"relation": REL}) or valid(error, {"bad": REL}):
            raise RuntimeError("unsafe cache eligibility")
        ps = http("/api/ps")["body"]["models"]
        if len(ps) != 1 or ps[0]["digest"] != os.environ["ARC_MODEL_DIGEST"]:
            raise RuntimeError("loaded fingerprint mismatch")
        return {
            "rows": rows,
            "concurrent": repeats,
            "concurrent_drift": [
                compare(rows[i]["single"]["relation"], r, "relation")
                for i, r in enumerate(repeats)
            ],
            "overlength": long,
            "error": error,
            "loaded": ps,
            "tolerance": TOL,
            "endpoint": "/api/decide",
            "version": http("/api/version"),
        }
    finally:
        server.terminate()
        try:
            server.wait(5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()


if __name__ == "__main__":
    print(json.dumps(run(), allow_nan=False))
