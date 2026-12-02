"""Private, two-decision continuation of the original Jev commission."""

import argparse
from collections import Counter, defaultdict
import csv
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
from arc_lab.bounded_loop import run, encode, digest
from .direction import profile, winnow, replay

ROOT = Path(__file__).resolve().parents[2]
ORIGINAL = "535ab8e3159aa8bd16ab6d91fb21a450a28fac4386ae1313765fdba80faa4898"
FILES = {
    "corpus.parquet": "243324b35f03d82bd6d98a5f575966876e86cad7ce16e5333a35b1b793dc4f45",
    "queries.parquet": "1c37956c5dc8b810b60302323c24d1a9e79e26411ba8f5ad9d0888642e2a9034",
    "train.tsv": "a53f2114831916c096b6c37d9e54da68cef4efdcdbd5ed46533601af972acf1d",
}
MENU = {
    "bm25": "H2/B0: score complete pinned SciFact corpus using BM25 on first 32 numerically ordered train qrel queries; known-relevant recall@1/5/10/50/100. CPU. No model and no scorer-relative oracle.",
    "composition": "H5: CPU structural count, compare exact pair memoisation vs complete-query caching on 96 novel ordered query compositions from overlapping candidate pools. No latency inference.",
    **{
        k: f"H3: actual Winnow CUDA paired cache/direct wall p50/p95 on 96 two-candidate queries with {n} zero-or-partial misses (queries containing misses), same singleton protocol."
        for k, n in [("rare3", 3), ("rare5", 5), ("rare8", 8)]
    },
}


def brief(path):
    original = path.read_bytes()
    if digest(original) != ORIGINAL:
        raise ValueError("wrong private original")
    removed = {3, 19, 154, 156, 158, 159, 166, 233, 234, 241, 248}
    lines = original.decode().splitlines()
    lines[173] = lines[173].split(". ", 1)[1]
    lines[-1] = lines[-1].split(" Begin by")[0]
    return "\n".join(s for i, s in enumerate(lines, 1) if i not in removed) + "\n"


def plan(packet):
    data = encode(packet)
    proc = subprocess.run(
        [ROOT / "runner/preflight", "plan"],
        input=data,
        capture_output=True,
        timeout=350,
    )
    if proc.returncode:
        raise RuntimeError(
            "isolated planner exit %d: %s"
            % (proc.returncode, proc.stderr.decode(errors="replace")[-350:])
        )
    events = []
    for line in proc.stdout.splitlines():
        if line.startswith(b"{"):
            events.append(json.loads(line))
    messages = [
        e["item"]["text"]
        for e in events
        if e.get("type") == "item.completed" and e["item"]["type"] == "agent_message"
    ]
    if not messages or not any(e.get("type") == "turn.completed" for e in events):
        raise ValueError("no completed inference")
    return json.loads(messages[-1]), dict(
        output_sha=digest(proc.stdout),
        input_sha=digest(data),
        usage=next(e.get("usage") for e in events if e.get("type") == "turn.completed"),
        thread=next(
            e.get("thread_id") for e in events if e.get("type") == "thread.started"
        ),
    )


def lexical(root):
    import duckdb

    for name, pin in FILES.items():
        if digest((root / name).read_bytes()) != pin:
            raise ValueError("dataset digest mismatch")
    con = duckdb.connect()

    def read(name, cols):
        return con.execute(
            "SELECT " + cols + " FROM read_parquet(?)", [str(root / name)]
        ).fetchall()

    docs = read("corpus.parquet", "cast(_id as integer),title || ' ' || text")
    queries = dict(read("queries.parquet", "cast(_id as integer),text"))
    gold = defaultdict(set)
    with (root / "train.tsv").open() as f:
        for row in csv.DictReader(f, delimiter="\t"):
            if float(row["score"]) > 0:
                gold[int(row["query-id"])].add(int(row["corpus-id"]))
    tok = lambda text: re.findall(r"[a-z0-9]+", text.lower())
    tokens = [(i, Counter(tok(t))) for i, t in docs]
    df = Counter()
    total = 0
    for _, c in tokens:
        df.update(c.keys())
        total += c.total()
    n = len(docs)
    avg = total / n
    records = []
    for q in sorted(gold)[:32]:
        terms = set(tok(queries[q]))

        def rank(item):
            i, c = item
            norm = 1.2 * (0.25 + 0.75 * c.total() / avg)
            return (
                -sum(
                    math.log1p((n - df[t] + 0.5) / (df[t] + 0.5))
                    * c[t]
                    * 2.2
                    / (c[t] + norm)
                    for t in sorted(terms)
                    if c[t]
                ),
                i,
            )

        ranking = [i for i, _ in sorted(tokens, key=rank)[:100]]
        records.append(
            {
                str(k): len(gold[q].intersection(ranking[:k])) / len(gold[q])
                for k in (1, 5, 10, 50, 100)
            }
        )
    return dict(dataset=FILES, n_docs=n, rows=records), dict(
        n_queries=len(records),
        n_docs=n,
        macro_known_recall={
            k: sum(r[k] for r in records) / len(records) for k in records[0]
        },
    )


def dispatch(key, base):
    if key == "bm25":
        return lexical(base / "artifacts")
    if key == "composition":
        trace = [(i % 12, (i // 12 + i) % 12 + 12) for i in range(96)]
        summary = dict(
            queries=len(trace),
            pair_calls=len(set(j for pair in trace for j in pair)),
            query_cache_pair_calls=2 * len(set(trace)),
            direct_calls=2 * len(trace),
        )
        return dict(trace=trace, summary=summary), summary
    if key not in ("rare3", "rare5", "rare8"):
        raise ValueError("unsupported experiment")
    root = base / "winnow-art"
    cfg = winnow.contract(root)
    raw = profile.execute(root, winnow=True, replay=True, scenario=key)
    return dict(cfg=cfg, raw=raw), replay.summarize(raw, (key,))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("base", type=Path)
    parser.add_argument("state", type=Path)
    args = parser.parse_args()
    base = args.base.resolve()
    os.umask(0o077)
    args.state.mkdir(mode=0o700, exist_ok=True)
    with (args.state / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        filtered = brief(base / "brief.md")
        commission = dict(
            original_sha256=ORIGINAL,
            filtered_sha256=digest(filtered.encode()),
            brief=filtered,
            status="Already provisioned: fixed Winnow E4B Q8_0, Ollaya v0.18.0 and checked adapters. Do not rebuild evaluator/environment or reselect model. CPU exact cache passed false/reopen/version/error checks. Directional dev: Decima 12/36, Laya 19/36, Winnow 35/36 and 11/12 full triples. Cross-encoder CPU/GPU parity on eight development pairs only. Fixed-cache single run on 96 two-candidate queries: direct p50/p95 79.981/82.648ms vs cached .076/42.792ms, 162/192 hits. Unique control direct 79.903/82.632ms vs cache 80.168/82.386ms, zero hits. No retrieval or holdout quality established. H1-H6 remain open at general workload level.",
            bounds="Sealed holdout, two planner calls, two serial experiments max, 240s worker deadline per GPU job, 1200s total; no purchases, exploration tools, new models or environment setup.",
        )
        with sqlite3.connect(args.state / "loop.db") as db:
            print(
                json.dumps(
                    run(db, commission, MENU, plan, lambda key: dispatch(key, base)),
                    indent=2,
                )
            )


if __name__ == "__main__":
    main()
