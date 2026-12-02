"""Trusted synthetic evaluator. The candidate is an enum, never executable code."""
import json
import random
import sys
import time


def measure(task, method, seed):
    rng = random.Random(seed)
    rows = [rng.randrange(48) for _ in range(256)]
    queries = [rng.randrange(64) for _ in range(128)] + [rows[0], 64]
    reference = [rows.count(q) if task == "count" else int(q in rows) for q in queries]
    start = time.perf_counter_ns()
    inspections = 0
    answers = []
    if method == "index":
        table = {}
        for value in rows:
            table[value] = table.get(value, 0) + 1
        inspections += len(rows)
    for q in queries:
        if method == "scan":
            found = 0
            for v in rows:
                inspections += 1
                if v == q:
                    found += 1
                    if task == "lookup":
                        break
        elif method == "index":
            inspections += 1
            found = table.get(q, 0)
        elif method == "constant":
            found = 0
        else:
            raise ValueError("unregistered treatment")
        answers.append(found if task == "count" else int(bool(found)))
    return dict(seed=seed, inspections=inspections, elapsed_ns=time.perf_counter_ns()-start,
                cases=len(queries), errors=sum(a != b for a, b in zip(answers, reference)))


if __name__ == "__main__":
    plan = json.load(sys.stdin)
    if plan["task"] not in ("count", "lookup"):
        raise SystemExit(2)
    print(json.dumps({m: [measure(plan["task"], m, seed) for seed in plan["seeds"]]
                      for m in ("scan", plan["candidate"])}))
