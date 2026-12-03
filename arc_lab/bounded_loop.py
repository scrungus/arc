"""Single-owner bounded decision loop. An ambiguous admission is never replayed."""

import hashlib
import json
from itertools import count, islice
import time
from uuid import uuid4

from . import token_usage
from .role_profiles import selection


class DispatchBlocked(Exception):
    """A separately metered dispatch was denied before launch."""


def encode(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def run(db, commission, menu, planner, dispatch, *, max_trials=2, max_calls=2,
        token_limit=None, observe_planner=None, campaign_db=None, campaign_id=None,
        emergency_max_calls=None):
    if not 1 <= max_calls <= 4 or not 0 <= max_trials <= 12:
        raise ValueError("invalid tranche limits")
    if emergency_max_calls is not None and emergency_max_calls < 1:
        raise ValueError("invalid emergency call limit")
    usage_db = campaign_db if campaign_db is not None else db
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
            if json.loads(history[0][1]).get("campaign_id") != campaign_id:
                raise ValueError("campaign accounting scope mismatch")
            if history[-1][0] == "finished":
                return json.loads(history[-1][1])
            raise RuntimeError("incomplete prior run; reconcile before further admission")
        token_usage.initialize(usage_db)
        start = time.time()
        record("start", dict(commission=commission, menu=menu, start=start, token_limit=token_limit, campaign_id=campaign_id))
    results = []
    decision = None
    calls = 0
    state = "budget exhausted"
    reviews = []
    turns = range(max_calls) if token_limit is None else count()
    if emergency_max_calls is not None:
        turns = islice(turns, emergency_max_calls)
    for turn in turns:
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
        if token_limit is not None:
            packet["reviews"] = reviews
            packet["instructions"] += (
                " You may choose review to analyze existing evidence without dispatching "
                "an experiment. Explain the new inference in rationale, or stop when done."
            )
        if time.time() - start > 800:
            raise TimeoutError("insufficient remaining wall time")
        operation = str(uuid4())
        profile = (commission.get("role_profiles", {}).get("mastermind") if isinstance(commission, dict) else None) or selection("mastermind")
        if not token_usage.reserve(usage_db, operation, token_limit, profile=profile):
            state = "token limit reached"
            break
        record("planner_reserved", dict(turn=turn + 1, operation=operation,
                                        input_sha256=digest(encode(packet))))
        calls += 1

        def account(receipt):
            return token_usage.observe(usage_db, operation, receipt.get("thread"), receipt.get("usage"))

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
        if token_limit is not None and key == "review":
            reviews.append(decision)
            if not accounted:
                state = "Codex usage unknown"
                break
            continue
        if key not in available:
            raise ValueError("unregistered or duplicate selection")
        if time.time() - start > 880:
            raise TimeoutError("insufficient dispatch time")
        record("experiment_reserved", dict(choice=key, turn=turn + 1))
        try:
            raw, summary = dispatch(key)
        except DispatchBlocked as exc:
            state = str(exc)
            record("dispatch_blocked", dict(choice=key, reason=state))
            break
        record("evidence", raw)
        results.append(
            dict(choice=key, summary=summary, evidence_sha256=digest(encode(raw)))
        )
        if not accounted:
            state = "Codex usage unknown"
            break
    else:
        if emergency_max_calls is not None and calls == emergency_max_calls:
            state = "emergency call limit reached"
    report = dict(
        results=results,
        last_decision=decision,
        planner_calls=calls,
        codex_usage=token_usage.summary(usage_db),
        token_limit=token_limit,
        experiments=len(results),
        elapsed_s=round(time.time() - start, 2),
        state=state,
    )
    if campaign_id is not None:
        report["campaign_id"] = campaign_id
        if campaign_db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='meter_origin'"
        ).fetchone():
            origin, = campaign_db.execute("SELECT predecessor FROM meter_origin").fetchone()
            report["token_metering"] = {"begins_after_report": origin,
                                        "historical_tokens_included": False}
        with campaign_db:
            campaign_db.execute("INSERT OR IGNORE INTO campaign_reports VALUES(?)",
                                (digest(encode(report)),))
    record("finished", report)
    return report
