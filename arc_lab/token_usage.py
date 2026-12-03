"""Codex exec JSON accounting for an ARC usage ledger. Never reads session logs."""

import json
from . import receipt_waiver


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS codex_attempts (
        operation TEXT PRIMARY KEY, resume_thread TEXT, thread TEXT,
        baseline_input INTEGER NOT NULL, baseline_output INTEGER NOT NULL,
        input_total INTEGER, output_total INTEGER, detail TEXT)""")


def summary(db):
    rows = db.execute("""SELECT input_total, output_total, baseline_input, baseline_output
                         FROM codex_attempts""")
    known = unknown = 0
    for incoming, outgoing, prev_in, prev_out in rows:
        if incoming is None:
            unknown += 1
        else:
            known += incoming - prev_in + outgoing - prev_out
    return {"known_tokens": known, "unknown_attempts": unknown, **receipt_waiver.report(db, known, unknown)}


def reserve(db, operation, limit=None, *, resume_thread=None, profile=None, task_id=None, closing=False, repair=None):
    """Commit admission before starting a process. Each retry needs a new operation."""
    if limit is not None and (type(limit) is not int or limit < 0):
        raise ValueError("token limit must be a nonnegative integer")
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='async_runs'").fetchone() and (
            db.execute("SELECT 1 FROM async_runs WHERE result IS NULL LIMIT 1").fetchone()
            or db.execute("SELECT 1 FROM async_ops WHERE phase='unknown' LIMIT 1").fetchone()
        ):
            raise RuntimeError("unresolved asynchronous tranche")
        state = summary(db)
        if receipt_waiver.blocks(state):
            raise RuntimeError("pending or unknown Codex usage; reconcile before retry")
        if state.get("measured_admission_ceiling") is not None and state["known_tokens"] >= state["measured_admission_ceiling"]:
            return False
        if profile:
            remaining = role_remaining(db,profile["role"])
            if remaining is not None and remaining <= 0:
                return False
        elif db.execute("SELECT 1 FROM sqlite_master WHERE name='campaign_role_limits'").fetchone() and db.execute("SELECT 1 FROM campaign_role_limits").fetchone():
            raise ValueError("role required for metered admission")
        from . import limit_policy
        soft=limit_policy.mode(db)=="soft"
        current=limit_policy.active(db) if soft else None
        if current and current[0]!=task_id:
            raise RuntimeError("unreconciled active campaign task")
        if task_id and current!=(task_id,):
            raise ValueError("operation has no active task")
        if closing:
            if not (soft and task_id and limit is not None and state["known_tokens"]>=limit and profile and profile["role"]=="mastermind"):
                raise ValueError("closing admission is not eligible")
            changed=db.execute("""UPDATE limit_tasks SET closing_operation=? WHERE id=? AND finished=0
                AND evidence IS NOT NULL AND reason IS NOT NULL AND closing_operation IS NULL""",(operation,task_id)).rowcount
            if changed!=1: raise ValueError("closing operation already consumed or ineligible")
        if not closing and limit is not None and state["known_tokens"] >= limit:
            return False
        baseline = (0, 0)
        if resume_thread is not None:
            baseline = db.execute("""SELECT input_total,output_total FROM codex_attempts
                WHERE thread=? ORDER BY rowid DESC LIMIT 1""", (resume_thread,)).fetchone()
            if baseline is None:
                raise ValueError("cannot charge a resumed thread without a known baseline")
        db.execute("""INSERT INTO codex_attempts
            (operation,resume_thread,baseline_input,baseline_output) VALUES(?,?,?,?)""",
                   (operation, resume_thread, *baseline))
        if profile is not None:
            db.execute("""CREATE TABLE IF NOT EXISTS codex_roles (
                operation TEXT PRIMARY KEY REFERENCES codex_attempts(operation),
                role TEXT NOT NULL, requested_model TEXT, requested_effort TEXT)""")
            db.execute("INSERT INTO codex_roles VALUES(?,?,?,?)",
                       (operation,profile["role"],profile["requested_model"],profile["requested_effort"]))
        if repair is not None:
            parent, binding = repair
            if (not profile or profile["role"] != "worker" or parent == operation or
                    not db.execute("SELECT 1 FROM codex_attempts WHERE operation=? AND input_total IS NOT NULL", (parent,)).fetchone()):
                raise ValueError("repair requires a settled parent worker")
            db.execute("CREATE TABLE IF NOT EXISTS repair_admissions(parent TEXT PRIMARY KEY, operation TEXT UNIQUE NOT NULL, binding_sha256 TEXT NOT NULL)")
            db.execute("INSERT INTO repair_admissions VALUES(?,?,?)",(parent,operation,binding))
        if task_id:
            db.execute("CREATE TABLE IF NOT EXISTS limit_task_operations(operation TEXT PRIMARY KEY, task_id TEXT NOT NULL)")
            db.execute("INSERT INTO limit_task_operations VALUES(?,?)",(operation,task_id))
    return True


def counts(usage):
    if not isinstance(usage, dict):
        return None
    incoming, outgoing = (usage.get(k) for k in ("input_tokens", "output_tokens"))
    if any(type(v) is not int or not 0 <= v < 2**63 for v in (incoming, outgoing)):
        return None
    if incoming == outgoing == 0 and usage.get("arc_verified_zero") is not True:
        return None
    for name, ceiling in (("cached_input_tokens", incoming), ("reasoning_output_tokens", outgoing)):
        if name in usage and (type(usage[name]) is not int or not 0 <= usage[name] <= ceiling):
            return None
    return incoming, outgoing


def observe(db, operation, thread, usage):
    """Apply one exec completion. Identical delivery is safe even after reopening."""
    values = counts(usage)
    if not isinstance(thread, str) or not thread or values is None:
        return False
    incoming, outgoing = values
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("""SELECT resume_thread,thread,input_total,output_total,
                            baseline_input,baseline_output FROM codex_attempts
                            WHERE operation=?""", (operation,)).fetchone()
        if row is None:
            raise ValueError("unreserved Codex operation")
        resume, previous, old_in, old_out, base_in, base_out = row
        if previous is not None:
            if (previous, old_in, old_out) != (thread, incoming, outgoing):
                raise ValueError("conflicting completion for Codex operation")
            return True
        if resume is None and db.execute(
            "SELECT 1 FROM codex_attempts WHERE thread=?", (thread,)
        ).fetchone():
            raise ValueError("reused Codex thread for fresh operation")
        if resume is not None and resume != thread:
            raise ValueError("unexpected resumed Codex thread")
        if resume and (incoming, outgoing) == (base_in, base_out):
            return False  # Restored baseline alone cannot prove fresh usage.
        if incoming < base_in or outgoing < base_out:
            raise ValueError("Codex thread counter regressed")
        db.execute("""UPDATE codex_attempts SET thread=?,input_total=?,output_total=?,detail=?
                      WHERE operation=?""", (thread, incoming, outgoing,
                      json.dumps(usage, sort_keys=True), operation))
    return True


def exec_receipt(events, *, successful_exit=False):
    """One exec invocation runs one turn. Accept duplicate identical JSONL records."""
    if not events or not all(isinstance(e, dict) for e in events):
        return {}
    kinds = [e.get("type") for e in events]
    if (kinds[0] != "thread.started" or kinds[-1] != "turn.completed"
            or "turn.failed" in kinds
            or kinds.count("turn.started") > 1):
        return {}
    if "error" in kinds:
        # CLI omits will_retry from the JSONL error. A verified process exit
        # and a single coherent terminal turn establish whether it recovered.
        if (successful_exit is not True or kinds.count("turn.started") != 1
                or kinds.count("thread.started") != 1
                or kinds.index("error") <= kinds.index("turn.started")
                or any(not isinstance(e.get("message"), str) or not e["message"]
                       for e in events if e.get("type") == "error")):
            return {}
    first_end = kinds.index("turn.completed")
    if any(k != "turn.completed" for k in kinds[first_end:]):
        return {}
    ids = [e.get("thread_id") for e in events if e.get("type") == "thread.started"]
    if not all(isinstance(value, str) for value in ids):
        return {}
    threads = set(ids)
    completions = [e.get("usage") for e in events if e.get("type") == "turn.completed"]
    if len(threads) != 1 or not completions or any(u != completions[0] for u in completions):
        return {}
    cli_usage = completions[0]
    if isinstance(cli_usage, dict) and "arc_verified_zero" in cli_usage:
        return {}  # Controller-only marker must never originate in raw CLI events.
    return {"thread": threads.pop(), "usage": cli_usage}


def campaign_scope(db, requested_limit, *, origin=None):
    """Read the immutable campaign budget or initialize it before its first turn."""
    from uuid import uuid4

    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS campaign_scope (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1),
            campaign_id TEXT NOT NULL, token_limit TEXT NOT NULL)""")
        row = db.execute("SELECT campaign_id,token_limit FROM campaign_scope").fetchone()
        if row is None:
            if requested_limit is None or requested_limit < 0:
                raise ValueError("a new token campaign requires an explicit limit")
            row = (str(uuid4()), str(requested_limit))
            db.execute("INSERT INTO campaign_scope VALUES(1,?,?)", row)
            if origin is not None:
                db.execute("CREATE TABLE meter_origin(predecessor TEXT,state_path TEXT)")
                db.execute("INSERT INTO meter_origin VALUES(?,?)", origin)
        campaign_id, limit = row[0], int(row[1])
        if requested_limit is not None and requested_limit != limit:
            raise ValueError("token limit differs from the saved campaign budget")
        initialize(db)
        db.execute("CREATE TABLE IF NOT EXISTS campaign_reports (sha TEXT PRIMARY KEY)")
    return campaign_id, limit


def role_totals(db):
    """Campaign charge by requested role/model. Cached input is never added to totals."""
    tagged = db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='codex_roles'"
    ).fetchone()
    fields = "r.role,r.requested_model" if tagged else "NULL,NULL"
    join = "LEFT JOIN codex_roles r USING(operation)" if tagged else ""
    # This field is from the trusted transport receipt, never the model-authored answer.
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='async_receipts'").fetchone():
        join += " LEFT JOIN async_receipts a ON a.id=codex_attempts.operation"
        fields += ",json_extract(a.receipt,'$.resolved_model')"
    else:
        fields += ",NULL"
    groups = {}
    for role, model, resolved, inp, out, prev_in, prev_out, detail in db.execute(
        f"SELECT {fields},input_total,output_total,baseline_input,baseline_output,detail FROM codex_attempts {join}"
    ):
        g = groups.setdefault(
            (role, model, resolved),
            dict(
                role=role,
                requested_model=model,
                resolved_model=resolved,
                input_tokens=0,
                output_tokens=0,
                cached_input_observed=0,
                cached_input_unavailable=0,
                unreported_receipts=0,
            ),
        )
        if inp is None:
            g["unreported_receipts"] += 1
            continue
        g["input_tokens"] += inp - prev_in
        g["output_tokens"] += out - prev_out
        cached = json.loads(detail or "{}").get("cached_input_tokens")
        if prev_in or type(cached) != int:
            g["cached_input_unavailable"] += 1
        else:
            g["cached_input_observed"] += cached
    return list(groups.values())


def role_remaining(db, role):
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='campaign_role_limits'"
    ).fetchone():
        return None
    cap = db.execute(
        "SELECT token_limit FROM campaign_role_limits WHERE role=?", (role,)
    ).fetchone()
    if not cap:
        return None
    totals = role_totals(db)
    if any(g["role"] is None for g in totals):
        raise ValueError("role allowance cannot attribute legacy untagged receipts")
    return cap[0] - sum(
        g["input_tokens"] + g["output_tokens"] for g in totals if g["role"] == role
    )
