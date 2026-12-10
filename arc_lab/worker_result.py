"""Private campaign ledger records, keyed by the reserved worker operation."""
import json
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


def project(raw):
    """Ordered diagnostic transcript. Do not store tool arguments, text or stdout."""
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
    row = db.execute("SELECT transcript FROM worker_archives WHERE operation=?", (operation,)).fetchone()
    if row is None:
        raise ValueError("no archived worker operation")
    data = json.loads(row[0]) if row[0] is not None else {"status": "missing", "events": []}
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='codex_launch_events'").fetchone():
        data["launch"] = [
            {"phase": phase, "code": code} for phase, code in db.execute(
                "SELECT phase,code FROM codex_launch_events WHERE operation=? ORDER BY id LIMIT 64",
                (operation,))
        ]
    return data


def deliver(db, planner_operation):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='worker_archives'").fetchone():
        return []
    with db:
        rows = db.execute("""UPDATE worker_archives SET delivered_to=?
             WHERE operation=(SELECT operation FROM worker_archives WHERE result_reason IS NOT NULL
             AND delivered_to IS NULL ORDER BY rowid LIMIT 1) RETURNING operation,result_reason""",
             (planner_operation,)).fetchall()
    return [dict(archive_ref=op, worker_reason=text) for op,text in rows]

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
