"""Private campaign ledger records, keyed by the reserved worker operation."""
import json
import re
from . import source_edits

MAX_REASON = 4096
MAX_EVENTS = 256


def reason(value):
    if not isinstance(value, dict) or "reason" not in value:
        return None
    text = value["reason"]
    if set(value) != {"reason"} or not isinstance(text, str) or not text.strip():
        raise source_edits.Rejected("wrong_fields")
    try:
        size = len(text.encode())
    except UnicodeEncodeError:
        raise source_edits.Rejected("invalid_utf8") from None
    if size > MAX_REASON:
        raise source_edits.Rejected("envelope_size")
    return text


CHECK_LINE = re.compile(r"cargo check (?:passed|failed \[(?:E[0-9]{4} src/main\.rs:[0-9]{1,8}(?: E[0-9]{4} src/main\.rs:[0-9]{1,8}){0,3})?\])|check unavailable(?: or limit reached)?")


def check_output(item):
    """The fixed arc/cargo_check server emits this finite diagnostic grammar."""
    result = item.get("result")
    blocks = result.get("content") if isinstance(result, dict) else None
    if isinstance(blocks, list) and len(blocks) == 1 and isinstance(blocks[0], dict):
        line = blocks[0].get("text")
        if isinstance(line, str) and len(line) <= 192:
            line = line.rstrip("\n")
            if CHECK_LINE.fullmatch(line):
                return line
    return None


def project(raw):
    """Ordered private transcript. Only registered diagnostic grammars may retain output."""
    rows = []
    partial = False
    for line in raw.splitlines():
        try:
            event = json.loads(line)
            tag = event["type"]
            if tag in ("turn.started", "turn.completed", "turn.failed", "error"):
                row = {"event": tag}
            elif tag in ("item.started", "item.completed"):
                item = event["item"]
                kind = item["type"]
                if kind not in ("file_change", "command_execution", "mcp_tool_call", "agent_message"):
                    continue
                row = {"event": tag, "kind": kind}
                if item.get("status") in ("completed", "failed", "in_progress"):
                    row["status"] = item["status"]
                if type(item.get("exit_code")) is int:
                    row["exit_code"] = item["exit_code"]
                if kind == "mcp_tool_call" and item.get("tool") == "cargo_check":
                    row["check"] = "cargo_check"
                    if item.get("server") == "arc" and (message := check_output(item)):
                        row["check_output"] = message
                    elif tag == "item.completed":
                        row["output_status"] = "omitted or unavailable"
                elif kind in ("command_execution","mcp_tool_call") and tag == "item.completed":
                    row["output_status"] = "unregistered output omitted"
            else:
                continue
        except (ValueError, TypeError, KeyError, AttributeError):
            partial = True
            continue
        if len(rows) == MAX_EVENTS:
            partial = True
            break
        rows.append(row)
    return dict(events=rows, status="partial" if partial else "captured")


def start(db, operation):
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS worker_archives(
          operation TEXT PRIMARY KEY, transcript TEXT, result_reason TEXT, delivered_to TEXT)""")
        db.execute("INSERT INTO worker_archives(operation) VALUES(?)", (operation,))


def capture(db, operation, transcript):
    with db:
        db.execute("UPDATE worker_archives SET transcript=? WHERE operation=? AND transcript IS NULL",
                   (json.dumps(transcript), operation))


def read(db, operation):
    row = db.execute("SELECT transcript,result_reason,delivered_to FROM worker_archives WHERE operation=?", (operation,)).fetchone()
    if row is None:
        raise ValueError("no archived worker operation")
    data = json.loads(row[0]) if row[0] is not None else {"status": "missing", "events": []}
    if row[1] is not None:
        data["worker_reason"] = row[1]
        data["planner_operation"] = row[2]
        attempt = db.execute("SELECT state FROM worker_handoffs WHERE planner=?",(row[2],)).fetchone() if has_handoffs(db) else None
        data["handoff_state"] = attempt[0] if attempt else ("legacy unverified" if row[2] else "queued")
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='codex_launch_events'").fetchone():
        data["launch"] = [
            {"phase": phase, "code": code} for phase, code in db.execute(
                "SELECT phase,code FROM codex_launch_events WHERE operation=? ORDER BY id LIMIT 64",
                (operation,))
        ]
    return data


def has_handoffs(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name='worker_handoffs'").fetchone() is not None


def deliver(db, planner_operation, packet=None):
    """Bind to a single admitted operation. A bound packet is never automatically replayed."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='worker_archives'").fetchone():
        return []
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS worker_handoffs(
            planner TEXT PRIMARY KEY, worker TEXT NOT NULL, state TEXT NOT NULL, packet TEXT NOT NULL)""")
        rows = db.execute("""UPDATE worker_archives SET delivered_to=?
             WHERE operation=(SELECT operation FROM worker_archives WHERE result_reason IS NOT NULL
             AND delivered_to IS NULL ORDER BY rowid LIMIT 1) RETURNING operation,result_reason""",
             (planner_operation,)).fetchall()
        messages = [dict(archive_ref=op, worker_reason=text) for op,text in rows]
        if rows:
            wire = dict(packet or {}, worker_results_as_untrusted_evidence=messages)
            db.execute("INSERT INTO worker_handoffs VALUES(?,?,'pending',?)",
                       (planner_operation, rows[0][0], json.dumps(wire)))
        return messages


def acknowledge(db, operation, receipt):
    """Require both a returned planner answer and its matching settled receipt."""
    if not has_handoffs(db):
        return
    from .token_usage import counts
    counters = counts(receipt.get("usage"))
    known = db.execute("SELECT thread,input_total,output_total FROM codex_attempts WHERE operation=?",
                       (operation,)).fetchone()
    if counters and known == (receipt.get("thread"), *counters):
        with db:
            db.execute("UPDATE worker_handoffs SET state='acknowledged' WHERE planner=? AND state='pending'",
                       (operation,))


def release_before_exec(db, operation):
    """Only the launcher can attest that Popen failed before starting the wrapper."""
    if not has_handoffs(db):
        return
    from . import token_usage
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='codex_launch_events'").fetchone():
        return
    phases = [p for p, in db.execute("SELECT phase FROM codex_launch_events WHERE operation=? ORDER BY id",(operation,))]
    if phases[-2:] != ["launch_intent","wrapper_exec_failed"] or "wrapper_started" in phases:
        return
    if not db.execute("SELECT 1 FROM worker_handoffs WHERE planner=? AND state='pending'",(operation,)).fetchone():
        return
    token_usage.observe(db,operation,operation,dict(input_tokens=0,output_tokens=0,arc_verified_zero=True))
    with db:
        db.execute("UPDATE worker_handoffs SET state='never started' WHERE planner=? AND state='pending'",(operation,))
        db.execute("UPDATE worker_archives SET delivered_to=NULL WHERE delivered_to=?",(operation,))

def recover_prelaunch(db):
    """Under the campaign writer lock, recover proven wrapper creation failures only."""
    if has_handoffs(db):
        for op, in db.execute("SELECT planner FROM worker_handoffs WHERE state='pending'").fetchall():
            release_before_exec(db, op)


if __name__ == "__main__":
    import argparse
    import sqlite3
    from pathlib import Path

    parser = argparse.ArgumentParser(description="Read one private ARC worker lifecycle log.")
    parser.add_argument("campaign_db", type=Path)
    parser.add_argument("operation")
    args = parser.parse_args()
    with sqlite3.connect(args.campaign_db.resolve().as_uri() + "?mode=ro", uri=True) as db:
        print(json.dumps(read(db, args.operation), indent=2))
