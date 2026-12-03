"""Single-owner bounded decision loop. An ambiguous admission is never replayed."""

import hashlib
import json
import sqlite3
import time
from uuid import uuid4

from . import token_usage


def encode(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def run(db, commission, menu, planner, dispatch, *, max_trials=2, max_calls=2,
        token_limit=None, observe_planner=None):
    if not 1 <= max_calls <= 4 or not 0 <= max_trials <= 12:
        raise ValueError("invalid tranche limits")
    db.execute(
        "CREATE TABLE IF NOT EXISTS loop_events(id INTEGER PRIMARY KEY,kind TEXT,payload BLOB,sha TEXT)"
    )

    def record(kind, value):
        data = encode(value)
        db.execute(
            "INSERT INTO loop_events(kind,payload,sha) VALUES(?,?,?)",
            (kind, data, digest(data)),
        )
        db.commit()

    with db:
        db.execute("BEGIN IMMEDIATE")
        history = list(db.execute("SELECT kind,payload,sha FROM loop_events ORDER BY id"))
        if history:
            if (
                any(digest(b) != h for _, b, h in history)
                or json.loads(history[0][1])["commission"] != commission
            ):
                raise ValueError("commission or ledger mismatch")
            if history[-1][0] == "finished":
                return json.loads(history[-1][1])
            raise RuntimeError("incomplete prior run; reconcile before further admission")
        token_usage.initialize(db)
        start = time.time()
        record("start", dict(commission=commission, menu=menu, start=start, token_limit=token_limit))
    results = []
    decision = None
    calls = 0
    state = "budget exhausted"
    for turn in range(max_calls):
        available = {
            k: v for k, v in menu.items() if k not in [r["choice"] for r in results]
        }
        if len(results) >= max_trials:
            available = {}
        packet = dict(
            commission=commission,
            available=available,
            results=results,
            turn=turn + 1,
            instructions="Choose the highest-value scientific uncertainty yourself. Choose one available action or stop. If the priority requires unavailable capability, say what and why; stop or choose useful independent work. Explain rejected alternatives and prediction. Return only a JSON object with four string keys: choice, rationale, alternatives, prediction. No tools.",
        )
        if time.time() - start > 800:
            raise TimeoutError("insufficient remaining wall time")
        operation = str(uuid4())
        if not token_usage.reserve(db, operation, token_limit):
            state = "token limit reached"
            break
        record("planner_reserved", dict(turn=turn + 1, operation=operation,
                                        input_sha256=digest(encode(packet))))
        calls += 1

        def account(receipt):
            return token_usage.observe(db, operation, receipt.get("thread"), receipt.get("usage"))

        if observe_planner:
            decision, receipt = observe_planner(packet, account)
        else:
            decision, receipt = planner(packet)
        accounted = account(receipt)
        if set(decision) != {
            "choice",
            "rationale",
            "alternatives",
            "prediction",
        } or any(type(v) != str or not 0 < len(v) <= 3500 for v in decision.values()):
            raise ValueError("invalid planner decision")
        key = decision["choice"]
        record("decision", dict(decision=decision, receipt=receipt))
        if key == "stop":
            state = "stopped"
            break
        if key not in available:
            raise ValueError("unregistered or duplicate selection")
        if time.time() - start > 880:
            raise TimeoutError("insufficient dispatch time")
        record("experiment_reserved", dict(choice=key, turn=turn + 1))
        raw, summary = dispatch(key)
        record("evidence", raw)
        results.append(
            dict(choice=key, summary=summary, evidence_sha256=digest(encode(raw)))
        )
        if not accounted:
            state = "Codex usage unknown"
            break
    report = dict(
        results=results,
        last_decision=decision,
        planner_calls=calls,
        codex_usage=token_usage.summary(db),
        token_limit=token_limit,
        experiments=len(results),
        elapsed_s=round(time.time() - start, 2),
        state=state,
    )
    record("finished", report)
    return report
