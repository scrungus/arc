"""Codex exec JSON accounting for one ARC job database. Never reads session logs."""

import json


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
    return {"known_tokens": known, "unknown_attempts": unknown}


def reserve(db, operation, limit=None, *, resume_thread=None):
    """Commit admission before starting a process. Each retry needs a new operation."""
    if limit is not None and (type(limit) is not int or limit < 0):
        raise ValueError("token limit must be a nonnegative integer")
    with db:
        db.execute("BEGIN IMMEDIATE")
        state = summary(db)
        if state["unknown_attempts"]:
            raise RuntimeError("pending or unknown Codex usage; reconcile before retry")
        if limit is not None and state["known_tokens"] >= limit:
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
    return True


def counts(usage):
    if not isinstance(usage, dict):
        return None
    incoming, outgoing = (usage.get(k) for k in ("input_tokens", "output_tokens"))
    if any(type(v) is not int or not 0 <= v < 2**63 for v in (incoming, outgoing)):
        return None
    if incoming == outgoing == 0:  # CLI emits Usage::default() without an update.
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


def exec_receipt(events):
    """One exec invocation runs one turn. Accept duplicate identical JSONL records."""
    threads = {e.get("thread_id") for e in events if e.get("type") == "thread.started"}
    completions = [e.get("usage") for e in events if e.get("type") == "turn.completed"]
    if len(threads) != 1 or not completions or any(u != completions[0] for u in completions):
        return {}
    return {"thread": threads.pop(), "usage": completions[0]}
