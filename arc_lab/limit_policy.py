"""Campaign-local token policy. All state transitions share the accounting database."""

import time
from . import token_usage, receipt_waiver


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS limit_policy_events (
        id INTEGER PRIMARY KEY, changed_at_ns INTEGER NOT NULL, mode TEXT NOT NULL,
        known_tokens INTEGER NOT NULL, token_limit TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS limit_tasks (
        id TEXT PRIMARY KEY, choice TEXT NOT NULL, reason TEXT, admitted_tokens INTEGER NOT NULL,
        evidence TEXT, closing_operation TEXT UNIQUE, finished INTEGER NOT NULL DEFAULT 0)""")
    db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS single_active_limit_task ON limit_tasks(finished) WHERE finished=0"
    )


def mode(db):
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='limit_policy_events'"
    ).fetchone():
        return "hard"
    row = db.execute(
        "SELECT mode FROM limit_policy_events ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return row[0] if row else "hard"


def configure(db, requested, limit):
    if requested not in ("hard", "soft"):
        raise ValueError("invalid token limit mode")
    with db:
        db.execute("BEGIN IMMEDIATE")
        initialize(db)
        totals = token_usage.summary(db)
        if totals["unknown_attempts"] or active(db):
            raise RuntimeError(
                "active task or unresolved Codex usage; policy unchanged"
            )
        if (
            requested != mode(db)
            or not db.execute("SELECT 1 FROM limit_policy_events").fetchone()
        ):
            db.execute(
                "INSERT INTO limit_policy_events VALUES(NULL,?,?,?,?)",
                (time.time_ns(), requested, totals["known_tokens"], str(limit)),
            )
    return dict(mode=requested, token_limit=limit, **totals)


def active(db):
    return db.execute("SELECT id FROM limit_tasks WHERE finished=0").fetchone()


def begin(db, task, choice, reason, limit):
    with db:
        db.execute("BEGIN IMMEDIATE")
        totals = token_usage.summary(db)
        if receipt_waiver.blocks(totals) or totals["known_tokens"] >= min(limit, totals.get("measured_admission_ceiling",limit)):
            return False
        db.execute(
            "INSERT INTO limit_tasks(id,choice,reason,admitted_tokens) VALUES(?,?,?,?)",
            (task, choice, reason, totals["known_tokens"]),
        )
        return True


def verified(db, task, evidence, limit):
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT reason FROM limit_tasks WHERE id=? AND finished=0 AND evidence IS NULL",
            (task,),
        ).fetchone()
        if not row:
            raise ValueError("task is not active")
        totals = token_usage.summary(db)
        close = bool(
            row[0]
            and not receipt_waiver.blocks(totals)
            and ("measured_admission_ceiling" not in totals or totals["known_tokens"] < totals["measured_admission_ceiling"])
            and totals["known_tokens"] >= limit
        )
        db.execute(
            "UPDATE limit_tasks SET evidence=?,finished=? WHERE id=?",
            (evidence, int(not close), task),
        )
        return close


def finish(db, task):
    with db:
        db.execute(
            "UPDATE limit_tasks SET finished=1 WHERE id=? AND evidence IS NOT NULL",
            (task,),
        )


def reject_worker(db, task, choice, worker, output_sha, journal_sha, reason):
    """Close exactly one settled delegation, recording failure independently of evidence."""
    import re
    if not all(isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v) for v in (output_sha, journal_sha)):
        raise ValueError("invalid failure provenance")
    entry = (task, worker, choice, output_sha, journal_sha, reason)
    with db:
        db.execute("BEGIN IMMEDIATE")
        if receipt_waiver.blocks(token_usage.summary(db)):
            raise ValueError("unresolved usage")
        db.execute("""CREATE TABLE IF NOT EXISTS worker_failures (
            task TEXT PRIMARY KEY, worker TEXT UNIQUE, choice TEXT, output_sha TEXT,
            journal_sha TEXT, reason TEXT)""")
        old = db.execute("SELECT * FROM worker_failures WHERE task=?", (task,)).fetchone()
        if old == entry and active(db) is None:
            return "already failed"
        if old or active(db) != (task,):
            raise ValueError("task mismatch")
        linked = db.execute("SELECT task_id FROM limit_task_operations WHERE operation=?", (worker,)).fetchone()
        for operation, role in ((worker, "worker"), (task, "mastermind")):
            receipt = db.execute("""SELECT role,thread,input_total,output_total FROM codex_roles
                JOIN codex_attempts USING(operation) WHERE operation=?""", (operation,)).fetchone()
            if not receipt or receipt[0] != role or not receipt[1] or None in receipt[2:]:
                raise ValueError("missing settled role receipt")
        if linked != (task,) or db.execute("""UPDATE limit_tasks SET finished=1
            WHERE id=? AND choice=? AND finished=0 AND evidence IS NULL AND closing_operation IS NULL""",
            (task, choice)).rowcount != 1:
            raise ValueError("task cannot be failed")
        db.execute("INSERT INTO worker_failures VALUES(?,?,?,?,?,?)", entry)
    return "failed"
