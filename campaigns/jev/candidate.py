"""One transaction per request. A missing row requests a score over stdio."""

import hashlib
import json
import sqlite3
import sys


def send(value):
    print(json.dumps(value), flush=True)


def key(request):
    raw = json.dumps(
        ["relation-v1", request],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()
    return hashlib.sha256(raw).hexdigest()


def main():
    request = json.loads(input())
    db = sqlite3.connect("relations.sqlite", timeout=2, isolation_level=None)
    try:
        db.execute(
            "CREATE TABLE IF NOT EXISTS relations (k TEXT PRIMARY KEY, v INTEGER NOT NULL CHECK(v IN (0,1)))"
        )
        db.execute("BEGIN IMMEDIATE")
        identity = key(request)
        row = db.execute("SELECT v FROM relations WHERE k=?", (identity,)).fetchone()
        if row is None:
            send({"score": request})
            reply = json.loads(input())
            if reply == {"error": True}:
                db.rollback()
                send({"error": True})
                return
            value = reply["value"]
            if type(value) is not bool:
                raise ValueError("expected boolean decision")
            db.execute("INSERT INTO relations VALUES (?,?)", (identity, int(value)))
        else:
            value = bool(row[0])
        db.commit()
        send({"value": value})
    finally:
        db.close()


if __name__ == "__main__":
    main()
