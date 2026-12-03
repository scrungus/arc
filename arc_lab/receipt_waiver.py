"""Operator-only exceptions for interrupted serial planner reservations."""
import time


def exists(db, table):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()


def report(db, known, unknown):
    if not exists(db, "receipt_waivers"):
        return {}
    rows = db.execute("""SELECT w.operation,a.input_total,w.measured_ceiling
        FROM receipt_waivers w JOIN codex_attempts a USING(operation) ORDER BY w.rowid""").fetchall()
    if not rows:
        return {}
    waived = [op for op, incoming, _ in rows if incoming is None]
    return dict(waived_unknown_operations=waived, waiver_history=[r[0] for r in rows],
                blocking_unknown_attempts=unknown-len(waived),
                measured_admission_ceiling=min(r[2] for r in rows),
                exact_total_available=unknown == 0, guaranteed_headroom=None)


def blocks(state):
    return state.get("blocking_unknown_attempts", state["unknown_attempts"])


def record(db, campaign, operation, reason, allowance, interrupted, checkpoint):
    from .token_usage import summary
    if not isinstance(reason, str) or not (1 <= len(reason.strip()) <= 500):
        raise ValueError("specific reason required")
    if type(allowance) is not int or not 0 < allowance < 2**63:
        raise ValueError("positive bounded additional measured allowance required")
    with db:
        db.execute("BEGIN IMMEDIATE")
        scope = db.execute("SELECT campaign_id,token_limit FROM campaign_scope WHERE singleton=1").fetchone()
        if not scope or scope[0] != campaign:
            raise ValueError("campaign mismatch")
        db.execute("""CREATE TABLE IF NOT EXISTS receipt_waivers (
            operation TEXT PRIMARY KEY, campaign TEXT NOT NULL, reason TEXT NOT NULL,
            allowance INTEGER NOT NULL, interrupted TEXT NOT NULL, checkpoint TEXT NOT NULL,
            recorded_ns INTEGER NOT NULL, known_at_waiver INTEGER NOT NULL, measured_ceiling INTEGER NOT NULL)""")
        args = (campaign,reason.strip(),allowance,interrupted,checkpoint)
        previous = db.execute("""SELECT campaign,reason,allowance,interrupted,checkpoint
            FROM receipt_waivers WHERE operation=?""", (operation,)).fetchone()
        if previous is not None:
            if previous != args:
                raise ValueError("waiver already recorded with different terms")
            return summary(db)
        if db.execute("SELECT input_total,output_total FROM codex_attempts WHERE operation=?", (operation,)).fetchone() != (None,None):
            raise ValueError("operation is not an unresolved reservation")
        active = db.execute("SELECT id,closing_operation,evidence FROM limit_tasks WHERE finished=0").fetchone() if exists(db,"limit_tasks") else None
        if active:
            if (active[1] != operation or not active[2] or not exists(db,"limit_task_operations") or
                db.execute("SELECT task_id FROM limit_task_operations WHERE operation=?", (operation,)).fetchone() != (active[0],)):
                raise ValueError("unrelated unfinished logical task requires separate reconciliation")
            # The experiment already has verified evidence. Abandon only its missing
            # closing interpretation, retaining the original operation and evidence.
            db.execute("UPDATE limit_tasks SET finished=1 WHERE id=? AND closing_operation=?", (active[0],operation))
        if exists(db,"async_runs") and db.execute("SELECT 1 FROM async_runs WHERE result IS NULL").fetchone():
            raise ValueError("unfinished asynchronous work")
        known = summary(db)["known_tokens"]
        ceiling = min(int(scope[1]), known + allowance)
        db.execute("INSERT INTO receipt_waivers VALUES(?,?,?,?,?,?,?,?,?)",
                   (operation,*args,time.time_ns(),known,ceiling))
        return summary(db)
