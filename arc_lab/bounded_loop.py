"""Single-owner bounded decision loop. An ambiguous admission is never replayed."""

import hashlib
import json
import sqlite3
import time


def encode(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def run(db, commission, menu, planner, dispatch, *, max_trials=2, max_calls=2):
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
    start = time.time()
    record("start", dict(commission=commission, menu=menu, start=start))
    results = []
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
        record(
            "planner_reserved", dict(turn=turn + 1, input_sha256=digest(encode(packet)))
        )
        if time.time() - start > 800:
            raise TimeoutError("insufficient remaining wall time")
        decision, receipt = planner(packet)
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
    report = dict(
        results=results,
        last_decision=decision,
        planner_calls=turn + 1,
        experiments=len(results),
        elapsed_s=round(time.time() - start, 2),
        state="stopped" if key == "stop" else "budget exhausted",
    )
    record("finished", report)
    return report
