"""Single-owner bounded decision loop. An ambiguous admission is never replayed."""

import hashlib
import json
from itertools import count, islice
import time
from uuid import uuid4

from . import token_usage, limit_policy
from .role_profiles import selection


class DispatchBlocked(Exception):
    """A separately metered dispatch was denied before launch."""


class WorkerRejected(ValueError):
    def __init__(self, worker, output_sha, journal_sha, reason):
        super().__init__(reason)
        self.audit = (worker, output_sha, journal_sha, reason)


def encode(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def run(db, commission, menu, planner, dispatch, *, max_trials=2, max_calls=2,
        token_limit=None, observe_planner=None, campaign_db=None, campaign_id=None,
        emergency_max_calls=None, task_dispatch=None, predicted_dispatch=None, launch_check=None, prepare_packet=None, checkpoint_packet=None, lookup=None, attach_lookup=None, worker_catalog=None, catalog_pin=None, note_choices=()):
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

    from . import pending_worker
    origin = commission.get("prior_report", {}) if isinstance(commission,dict) else {}
    queued = None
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
                saved = json.loads(history[-1][1])
                if "pending_worker" not in saved:
                    return saved
                origin = saved
            elif history[-1][0]=="decision" and campaign_db is not None and token_usage.receipt_waiver.exists(campaign_db,"catalog_handoffs"):
                operations = [json.loads(blob)["operation"] for kind,blob,_ in history if kind=="planner_reserved"]
                row = campaign_db.execute("SELECT origin FROM catalog_handoffs WHERE task=?", (operations[-1],)).fetchone() if operations else None
                if not row:
                    raise RuntimeError("incomplete prior run; reconcile before further admission")
                origin = json.loads(row[0])
            elif not (len(history)==1 and "pending_worker" in origin):
                raise RuntimeError("incomplete prior run; reconcile before further admission")
        else:
            token_usage.initialize(usage_db)
            start = time.time()
            record("start", dict(commission=commission, menu=menu, start=start, token_limit=token_limit, campaign_id=campaign_id))
    if "pending_worker" in origin:
        completed = pending_worker.resume(usage_db,origin,campaign_id,worker_catalog or {},catalog_pin,
                                           menu,token_limit,predicted_dispatch,commission.get("role_profiles",{}).get("worker"))
        with db:
            db.execute("UPDATE loop_events SET kind='handoff' WHERE kind='finished'")
            record("finished",completed)
        return completed
    if campaign_db is not None and token_usage.receipt_waiver.exists(campaign_db,"catalog_handoffs") and campaign_db.execute(
        "SELECT 1 FROM catalog_handoffs WHERE phase IN ('queued','claimed')").fetchone():
        raise RuntimeError("resume the pending worker checkpoint before a new planner admission")
    results = []
    trials_used = 0
    decision = None
    calls = 0
    state = "budget exhausted"
    soft=campaign_db is not None and token_limit is not None and limit_policy.mode(usage_db)=="soft"
    closing_task=None
    recalled_ids = set()
    lookup_count = 0
    lookup_receipts = set()
    lookup_delta = None
    decision_packet = None
    reviews = []
    failed_worker = None
    turns = range(max_calls) if token_limit is None else count()
    if emergency_max_calls is not None:
        turns = islice(turns, emergency_max_calls)
    for turn in turns:
        available = {
            k: v for k, v in menu.items() if k not in [r["choice"] for r in results]
        }
        if trials_used >= max_trials:
            available = {}
        packet = dict(
            commission=commission,
            available=available,
            results=results,
            turn=turn + 1,
            instructions="Choose the highest-value scientific uncertainty yourself. Choose one available action or stop. If the priority requires unavailable capability, say what and why; stop or choose useful independent work. Explain rejected alternatives and prediction. Return only a JSON object with four string keys: choice, rationale, alternatives, prediction. No tools.",
        )
        if isinstance(commission,dict) and "remaining_trial_slots" in commission:
            packet["commission"] = dict(commission, remaining_trial_slots=max_trials-trials_used)
        if token_limit is not None:
            packet["reviews"] = reviews
            packet["instructions"] += (
                " You may choose review to analyze existing evidence without dispatching "
                "an experiment. Explain the new inference in rationale, or stop when done."
            )
        if soft:
            packet["instructions"] += " For a task selection only, optionally supply closing_reason if its verified result will require a final scientific interpretation."
        if closing_task:
            packet=dict(task_id=closing_task, result=results[-1], instructions="Interpret only the verified result of this task. Return only a JSON object with choice=stop, rationale, alternatives and prediction. No dispatch or continuation.")
        if prepare_packet:
            packet = prepare_packet(packet)
            if not closing_task and (lookup_delta is not None or recalled_ids):
                packet = attach_lookup(packet, lookup_delta, recalled_ids)
                lookup_delta = None
            if not closing_task:
                decision_packet = packet
        if time.time() - start > 800:
            raise TimeoutError("insufficient remaining wall time")
        operation = str(uuid4())
        profile = (commission.get("role_profiles", {}).get("mastermind") if isinstance(commission, dict) else None) or selection("mastermind")
        if launch_check:
            launch_check(usage_db, operation)
        if not token_usage.reserve(usage_db, operation, token_limit, profile=profile,task_id=closing_task,closing=bool(closing_task)):
            state = "token limit reached"
            break
        from .worker_result import deliver
        worker_messages = deliver(usage_db, operation, packet)
        if worker_messages:
            packet = dict(packet, worker_results_as_untrusted_evidence=worker_messages)
        record("planner_reserved", dict(turn=turn + 1, operation=operation,
                                        input_sha256=digest(encode(packet))))
        calls += 1

        def account(receipt):
            return token_usage.observe(usage_db, operation, receipt.get("thread"), receipt.get("usage"))

        account.operation_id = operation
        if launch_check:
            from .launcher import phase
            account.launch_phase = lambda name, code: phase(usage_db, operation, name, code)
        try:
            if observe_planner:
                decision, receipt = observe_planner(packet, account)
            else:
                decision, receipt = planner(packet)
        except Exception:
            from .worker_result import release_before_exec
            release_before_exec(usage_db, operation)
            raise
        accounted = account(receipt)
        if accounted and worker_messages:
            from .worker_result import acknowledge
            acknowledge(usage_db, operation, receipt)
        reason=decision.pop("closing_reason",None) if soft and not closing_task else None
        if reason is not None and (not isinstance(reason,str) or not 0<len(reason.strip())<=500):
            raise ValueError("invalid closing reason")
        if set(decision) != {
            "choice",
            "rationale",
            "alternatives",
            "prediction",
        } or any(type(v) != str or not 0 < len(v) <= 3500 for v in decision.values()):
            raise ValueError("invalid planner decision")
        key = decision["choice"]
        record("decision", dict(decision=decision, receipt=receipt))
        if closing_task:
            limit_policy.finish(usage_db,closing_task)
            state="Codex usage unknown" if not accounted else "token limit reached"
            if key!="stop":
                record("closing_selection_denied",dict(task_id=closing_task))
            break
        if lookup and key.startswith("recall:"):
            if not accounted:
                state = "Codex usage unknown"
                break
            if lookup_count >= 8:
                state = "recall limit reached"
                break
            lookup_count += 1
            lookup_delta = lookup(commission, packet, key, lookup_receipts)
            lookup_receipts.add(lookup_delta["query_sha256"])
            if lookup_delta["status"] == "found":
                recalled_ids.add(lookup_delta["evidence_id"])
            record("evidence_recall", {k:v for k,v in lookup_delta.items() if k!="values"})
            continue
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
        # A plan returned by an over-budget turn is not yet an admitted experiment.
        if token_limit is not None and token_usage.summary(usage_db)["known_tokens"] >= token_limit:
            state="token limit reached"
            break
        if (accounted and worker_catalog and key.startswith("worker:") and key[7:] in worker_catalog
                and emergency_max_calls is not None and calls == emergency_max_calls):
            queued = dict(task=operation, choice=key, spec=worker_catalog[key[7:]], catalog_sha256=catalog_pin,
                          worker_profile=commission.get("role_profiles",{}).get("worker"),
                          prediction=decision["prediction"], decision_sha256=digest(encode(decision)))
            state="authorized worker pending"
            break
        task_id=operation if soft else None
        if soft and not limit_policy.begin(usage_db,task_id,key,reason,token_limit):
            state="Codex usage unknown" if not accounted else "token limit reached"
            break
        trials_used += 1
        record("experiment_reserved", dict(choice=key, turn=turn + 1,task_id=task_id))
        try:
            if predicted_dispatch:
                raw, summary = predicted_dispatch(key, task_id, decision["prediction"])
            else:
                raw, summary = task_dispatch(key,task_id) if soft and task_dispatch else dispatch(key)
        except WorkerRejected as exc:
            if soft:
                limit_policy.reject_worker(usage_db, task_id, key, *exc.audit)
            record("worker_failed", dict(task_id=task_id or operation, worker=exc.audit[0],
                                         output_sha=exc.audit[1], journal_sha=exc.audit[2], reason=exc.audit[3]))
            failed_worker = dict(task=task_id or operation, choice=key, worker=exc.audit[0],
                                 journal_sha256=exc.audit[2],reason=exc.audit[3],archive_ref=exc.audit[0])
            state = "worker artifact rejected"
            break
        except DispatchBlocked as exc:
            state = str(exc)
            record("dispatch_blocked", dict(choice=key, reason=state))
            break
        record("evidence", raw)
        results.append(
            dict(choice=key, summary=summary, evidence_sha256=digest(encode(raw)))
        )
        if key in note_choices:
            results[-1]["request_note"] = dict(rationale=decision["rationale"], prediction=decision["prediction"],
                                               decision_sha256=digest(encode(decision)))
        if soft and limit_policy.verified(usage_db,task_id,results[-1]["evidence_sha256"],token_limit):
            closing_task=task_id
        if not accounted:
            state = "Codex usage unknown"
            break
    else:
        if emergency_max_calls is not None and calls == emergency_max_calls:
            state = "emergency call limit reached"
    if closing_task:
        limit_policy.finish(usage_db,closing_task)
    report = dict(
        results=results,
        last_decision=decision,
        planner_calls=calls,
        codex_usage=token_usage.summary(usage_db),
        token_limit=token_limit,
        experiments=len(results),
        trial_limit=max_trials,
        trials_used=trials_used,
        elapsed_s=round(time.time() - start, 2),
        state=state,
    )
    if failed_worker:
        report["failed_worker"] = failed_worker
    if queued:
        report["pending_worker"] = queued
    if checkpoint_packet and decision_packet is not None:
        report["compact_state"] = checkpoint_packet(decision_packet, results, commission)
    if "research_context" in commission:
        report["research_context"] = commission["research_context"]
    if campaign_id is not None:
        report["campaign_id"] = campaign_id
        report["token_limit_mode"] = "soft" if soft else "hard"
        if campaign_db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='meter_origin'"
        ).fetchone():
            origin, = campaign_db.execute("SELECT predecessor FROM meter_origin").fetchone()
            report["token_metering"] = {"begins_after_report": origin,
                                        "historical_tokens_included": False}
        with campaign_db:
            if queued:
                pending_worker.save(campaign_db,report)
            campaign_db.execute("INSERT OR IGNORE INTO campaign_reports VALUES(?)",
                                (digest(encode(report)),))
    record("finished", report)
    return report
