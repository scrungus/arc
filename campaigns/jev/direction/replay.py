"""Deterministic two-candidate query replay. One serial caller for both arms."""

import hashlib
import json
import math
import sqlite3
import statistics
import time
from pathlib import Path


def trace(scenario):
    for i in range(96):
        # Four recurring pairs of candidates overlap; every fourth query has one fresh candidate.
        if scenario == "overlap":
            hot = (i % 3) * 2
            yield (hot, hot + 1) if i % 4 != 3 else (hot, 1000 + i)
        elif scenario == "unique":
            yield (2 * i, 2 * i + 1)
        elif scenario in ("rare3", "rare5", "rare8"):
            # One compulsory cold query then exactly N-1 partial misses.
            misses = {"rare3": 3, "rare5": 5, "rare8": 8}[scenario]
            yield (0, 1000 + i if i and i % 12 == 0 and i // 12 < misses else 1)
        else:
            raise ValueError("unknown scenario")


def case(i):
    return {
        "state": f"The case contains token {i}. The stamp is outside the case. LEFT: case. RIGHT: token {i}.",
        "relation": "contains",
    }


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def measure(invoke, question, fingerprint, directory, scenarios=("overlap", "unique")):
    warm = invoke(case(-1))
    output = {"warm_load_ns": warm["load_duration"], "scenarios": {}}
    for scenario in scenarios:
        db = sqlite3.connect(Path(directory) / (scenario + ".sqlite"))
        db.execute("CREATE TABLE pairs(key BLOB PRIMARY KEY, result BLOB NOT NULL)")
        records = []
        try:
            for index, ids in enumerate(trace(scenario)):
                observations = {}
                for arm in (
                    ("direct", "cache") if index % 2 == 0 else ("cache", "direct")
                ):
                    hits = []
                    backend = []
                    answers = []
                    start = time.perf_counter_ns()
                    for i in ids:
                        c = case(i)
                        if arm == "cache":
                            cpu = time.thread_time_ns()
                            key = hashlib.sha256(
                                canonical(
                                    [fingerprint, "choice-v1", c["state"], question(c)]
                                )
                            ).digest()
                            row = db.execute(
                                "SELECT result FROM pairs WHERE key=?", (key,)
                            ).fetchone()
                            if row:
                                answers.append(json.loads(row[0]))
                                hits.append(time.thread_time_ns() - cpu)
                                continue
                        response = invoke(c)
                        if response["load_duration"]:
                            raise ValueError("model reloaded inside measurement")
                        value = response["answers"]["r"]
                        answers.append(value)
                        backend.append(response["eval_duration"])
                        if arm == "cache":
                            with db:
                                db.execute(
                                    "INSERT INTO pairs VALUES(?,?)",
                                    (key, canonical(value)),
                                )
                    wall = time.perf_counter_ns() - start
                    observations[arm] = dict(
                        wall_ns=wall,
                        backend_ns=backend,
                        hit_cpu_ns=hits,
                        answers=answers,
                    )
                records.append(observations)
            output["scenarios"][scenario] = records
        finally:
            db.close()
    return output


def summarize(raw, scenarios=("overlap", "unique")):
    results = {}
    for scenario in scenarios:
        records = raw["scenarios"][scenario]
        if len(records) != 96 or any(
            len(r["direct"]["answers"]) != 2
            or r["direct"]["answers"] != r["cache"]["answers"]
            for r in records
        ):
            raise ValueError("incomplete or discordant pair answers")
        for arm in ("direct", "cache"):
            rows = [r[arm] for r in records]
            times = sorted(r["wall_ns"] / 1e6 for r in rows)
            hits = [t for r in rows for t in r["hit_cpu_ns"]]
            calls = sum(len(r["backend_ns"]) for r in rows)
            expected = (
                len(set(i for ids in trace(scenario) for i in ids))
                if arm == "cache"
                else 192
            )
            if calls != expected or calls + len(hits) != 192:
                raise ValueError("incorrect cache accounting")
            results[scenario + "_" + arm] = dict(
                p50_ms=statistics.median(times),
                p95_ms=times[math.ceil(0.95 * len(times)) - 1],
                hits=len(hits),
                inferences=calls,
                all_hits=sum(len(r["hit_cpu_ns"]) == 2 for r in rows),
                hit_cpu_us=statistics.mean(hits) / 1000 if hits else None,
            )
    return results
