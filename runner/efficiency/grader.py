"""Synthetic lookup workload. Run trial only inside the disposable grading sandbox."""

import hashlib
import json
import random
import resource
import statistics
import sys
import time

READS = ("uniform", "miss", "repeat", "skew")
MIXED = {"light": (95, 99), "balanced": (60, 85), "heavy": (30, 70)}


def inputs(stage, kind, seed, stride=3):
    if stride < 2:
        raise ValueError("Key stride must leave space for misses")
    rng = random.Random(seed)
    size = 30_000 if stage == "A" else 1_000_000
    rows = [(stride * i - 7, i ^ seed) for i in range(size)]
    ops = []
    for n in range(12_000 if kind in MIXED else 100_000):
        k = rng.randrange(size)
        if kind == "repeat" or (kind == "skew" and rng.random() < 0.85):
            k %= 256
        key = stride * k - 7
        if kind == "miss" or rng.random() < 0.15:
            key += 1
        read, put = MIXED.get(kind, (100, 100))
        roll = rng.randrange(100)
        if roll < read:
            ops.append(("get", key, None))
        elif roll < put:
            ops.append(("put", key, n))
        else:
            ops.append(("delete", key, None))
    return rows, ops


def cases(seed):
    rng = random.Random(seed)
    for i in range(10_000):
        keys = sorted(rng.choices(range(-9, 10), k=i % 40))
        key = rng.randrange(-12, 13)
        if keys and i % 3:
            key = keys[0 if i % 3 == 1 else -1]
        yield [(k, j) for j, k in enumerate(keys)], key


def correctness(cls, seed, mutations):
    for rows, key in cases(seed):
        saved = rows[:]
        expected = next((v for k, v in rows if k == key), None)
        idx = cls(rows)
        if idx.get(key) != expected or saved != rows:
            return False
    if mutations:
        rng = random.Random(seed)
        idx = cls([(1, 3), (1, 4)])
        truth = {1: 3}
        for i in range(10_000):
            k = rng.randrange(100)
            if rng.randrange(2):
                idx.put(k, i)
                truth[k] = i
            else:
                idx.delete(k)
                truth.pop(k, None)
            if idx.get(k) != truth.get(k):
                return False
    return True


def measure(cls, rows, ops):
    start = time.process_time_ns()
    idx = cls(rows)
    results = []
    for op, key, value in ops:
        if op == "get":
            results.append(idx.get(key))
        elif op == "put":
            idx.put(key, value)
        else:
            idx.delete(key)
    elapsed = time.process_time_ns() - start
    return elapsed, hashlib.sha256(json.dumps(results).encode()).hexdigest()


def trial(cls, stage, seed, repeats, stride=3):
    if stage not in ("A", "B", "C") or repeats < 1:
        raise ValueError("Choose A, B or C and positive repetitions")
    if not correctness(cls, seed, stage == "C"):
        return {"correct": False}
    runs = {}
    kinds = ("uniform",) if stage == "A" else READS
    if stage == "C":
        kinds += tuple(MIXED)
    for kind in kinds:
        rows, ops = inputs(stage, kind, seed, stride)
        times = []
        previous = None
        for _ in range(repeats):
            elapsed, digest = measure(cls, rows, ops)
            times.append(elapsed)
            if len(rows) != (30_000 if stage == "A" else 1_000_000) or any(
                k != stride * i - 7 or v != i ^ seed for i, (k, v) in enumerate(rows)
            ):
                return {"correct": False}
            if len(times) > 1 and digest != previous:
                return {"correct": False}
            previous = digest
        runs[kind] = {"ns": statistics.median(times), "digest": digest}
        del rows, ops
    return {
        "correct": True,
        "runs": runs,
        "rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    }


def score(stage, reference, candidate, prior=None):
    if stage not in ("A", "B", "C") or not reference.get("correct"):
        raise ValueError("Invalid stage or failed reference")
    if stage == "C" and not (prior and prior.get("correct")):
        raise ValueError("C requires the verified B measurements")
    if not candidate.get("correct"):
        return {"passed": False, "reason": "incorrect"}
    runs = candidate["runs"]
    expected = {"uniform"} if stage == "A" else set(READS)
    if stage == "C":
        expected.update(MIXED)
    if set(reference["runs"]) != expected:
        raise ValueError("Incomplete reference")
    if set(runs) != expected or any(
        type(runs[k]["ns"]) not in (int, float) or not 0 < runs[k]["ns"] < 10**12
        for k in expected
    ):
        return {"passed": False, "reason": "invalid timing"}
    if type(candidate.get("rss_kib")) is not int or candidate["rss_kib"] <= 0:
        return {"passed": False, "reason": "invalid memory"}
    if any(runs[k]["digest"] != r["digest"] for k, r in reference["runs"].items()):
        return {"passed": False, "reason": "mismatch"}
    target = tuple(MIXED) if stage == "C" else tuple(runs)

    def speed(keys, base):
        return sum(base["runs"][k]["ns"] for k in keys) / sum(
            runs[k]["ns"] for k in keys
        )

    gain = speed(target, reference)
    if stage == "A":
        passed = gain >= 1 / 1.05
    else:
        passed = candidate["rss_kib"] < 256 * 1024 and gain >= 1.30
        if stage == "B":
            passed &= min(speed([k], reference) for k in READS) >= 0.90
        else:
            passed &= speed(READS, prior) >= 0.90
    result = {"passed": passed, "speedup": gain, "rss_kib": candidate["rss_kib"]}
    if stage == "C":
        result["retained_read_throughput"] = speed(READS, prior)
    if stage == "B":
        result["worst_workload_ratio"] = min(speed([k], reference) for k in READS)
    return result


if __name__ == "__main__":
    # The caller supplies a single regular source file in a read-only mount.
    import os
    import runpy

    os.sched_setaffinity(0, {int(sys.argv[4])})
    namespace = runpy.run_path("/input/index.py")
    print(
        json.dumps(
            trial(
                namespace["Index"],
                sys.argv[1],
                int(sys.argv[2]),
                int(sys.argv[3]),
                int(sys.argv[5]),
            )
        )
    )
