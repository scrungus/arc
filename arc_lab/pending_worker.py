"""Single serial catalog handoff. The campaign writer lock spans claim through evaluation."""
import json
from . import token_usage, limit_policy
from .bounded_loop import encode, digest, WorkerRejected


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS catalog_handoffs(
        task TEXT PRIMARY KEY, origin_sha TEXT UNIQUE NOT NULL, origin BLOB NOT NULL,
        phase TEXT NOT NULL, outcome BLOB, outcome_sha TEXT, evidence BLOB)""")


def save(db, report):
    blob = encode(report)
    initialize(db)
    db.execute("INSERT INTO catalog_handoffs(task,origin_sha,origin,phase) VALUES(?,?,?,'queued')",
               (report["pending_worker"]["task"], digest(blob), blob))


def resume(db, origin, campaign, catalog, catalog_pin, menu, limit, dispatch, worker_profile):
    item = origin["pending_worker"]
    task, key = item["task"], item["choice"]
    blob = encode(origin)
    row = db.execute("SELECT origin_sha,origin,phase,outcome,outcome_sha FROM catalog_handoffs WHERE task=?",
                     (task,)).fetchone()
    if (not row or row[:2] != (digest(blob), blob) or origin.get("campaign_id") != campaign or
        not db.execute("SELECT 1 FROM campaign_reports WHERE sha=?", (digest(blob),)).fetchone()):
        raise ValueError("unverified worker checkpoint")
    if row[2] == "done":
        if digest(row[3]) != row[4]:
            raise ValueError("worker outcome checksum mismatch")
        return json.loads(row[3])
    if row[2] != "queued":
        raise RuntimeError("worker claim unresolved; inspect before any further dispatch")
    if (key not in menu or not key.startswith("worker:") or catalog.get(key[7:]) != item["spec"]
            or worker_profile != item["worker_profile"] or item["catalog_sha256"] != catalog_pin or not dispatch):
        raise ValueError("pending worker is no longer approved under the pinned catalog")
    state = token_usage.summary(db)
    remaining = token_usage.role_remaining(db, "worker")
    if (token_usage.receipt_waiver.blocks(state) or limit is None or
        state["known_tokens"] >= min(limit,state.get("measured_admission_ceiling",limit)) or
        (remaining is not None and remaining <= 0)):
        raise RuntimeError("pending worker blocked by usage or budget")
    soft = limit_policy.mode(db) == "soft"
    if soft and limit_policy.active(db):
        raise RuntimeError("another logical task is active")
    with db:
        if db.execute("UPDATE catalog_handoffs SET phase='claimed' WHERE task=? AND phase='queued'",
                      (task,)).rowcount != 1:
            raise RuntimeError("worker already claimed")
    # After claim, ambiguity always stops. The admitted worker repeats all ordinary
    # token, launcher, workspace and evaluator checks before returning its result.
    if soft and not limit_policy.begin(db, task, key, None, limit):
        raise RuntimeError("worker admission denied after claim")
    report = dict(origin)
    del report["pending_worker"]
    report["trials_used"] = origin.get("trials_used",len(origin["results"])) + 1
    report.update(resumed_worker=task, resumed_from=digest(blob), resume_planner_calls=0)
    raw = None
    try:
        raw, result = dispatch(key, task if soft else None, item["prediction"])
    except WorkerRejected as exc:
        if soft:
            limit_policy.reject_worker(db, task, key, *exc.audit)
        report.update(state="worker artifact rejected", failed_worker=dict(task=task,choice=key,worker=exc.audit[0],
                      journal_sha256=exc.audit[2],reason=exc.audit[3],archive_ref=exc.audit[0]))
    else:
        pin = digest(encode(raw))
        if soft:
            limit_policy.verified(db, task, pin, limit)
        report["results"] = origin["results"] + [dict(choice=key,summary=result,evidence_sha256=pin)]
        report.update(state="pending worker completed", experiments=len(report["results"]))
    report["codex_usage"] = token_usage.summary(db)
    encoded = encode(report)
    with db:
        db.execute("UPDATE catalog_handoffs SET phase='done',outcome=?,outcome_sha=?,evidence=? WHERE task=?",
                   (encoded,digest(encoded),encode(raw) if raw is not None else None,task))
        db.execute("INSERT OR IGNORE INTO campaign_reports VALUES(?)",(digest(encoded),))
    return report
