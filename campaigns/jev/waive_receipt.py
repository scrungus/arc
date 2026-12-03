"""Inspect or acknowledge one abandoned serial planner turn. Never starts a provider."""
import argparse
from contextlib import closing
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from uuid import UUID
from arc_lab.receipt_waiver import record


def inspect(meter, interrupted, predecessor):
    def events(path):
        with closing(sqlite3.connect(path.resolve(strict=True).as_uri()+"?mode=ro", uri=True)) as db:
            rows = db.execute("SELECT kind,payload,sha FROM loop_events ORDER BY id").fetchall()
        if not rows or any(hashlib.sha256(blob).hexdigest()!=pin for _,blob,pin in rows):
            raise ValueError("journal integrity check failed")
        return rows
    rows = events(interrupted)
    prior = events(predecessor)
    if rows[0][0] != "start" or rows[-1][0] != "planner_reserved" or prior[-1][0] != "finished":
        raise ValueError("expected interrupted serial planner and finished predecessor")
    start = json.loads(rows[0][1])
    campaign = start["campaign_id"]
    op = json.loads(rows[-1][1])["operation"]
    if str(UUID(op)) != op or not campaign:
        raise ValueError("invalid campaign reservation")
    pin = prior[-1][2]
    if (start["commission"].get("prior_report_sha256") != pin or
        json.loads(prior[-1][1]).get("campaign_id") != campaign or
        meter.execute("SELECT campaign_id FROM campaign_scope WHERE singleton=1").fetchone() != (campaign,) or
        not meter.execute("SELECT 1 FROM campaign_reports WHERE sha=?", (pin,)).fetchone()):
        raise ValueError("predecessor or campaign mismatch")
    return dict(campaign=campaign,operation=op,interrupted=rows[-1][2],checkpoint=pin)


def allows_replacement(meter, interrupted, predecessor):
    """A named waiver can release only its original, never-dispatched successor."""
    from arc_lab.receipt_waiver import exists
    if not exists(meter,"receipt_waivers") or not interrupted.is_file():
        return False
    with closing(sqlite3.connect(interrupted.resolve().as_uri()+"?mode=ro",uri=True)) as journal:
        if [k for k, in journal.execute("SELECT kind FROM loop_events ORDER BY id")] != ["start","planner_reserved"]:
            return False
    proof=inspect(meter,interrupted,predecessor)
    return bool(meter.execute("""SELECT 1 FROM receipt_waivers WHERE campaign=:campaign AND operation=:operation
        AND interrupted=:interrupted AND checkpoint=:checkpoint""",proof).fetchone())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base",type=Path)
    parser.add_argument("interrupted",type=Path)
    parser.add_argument("predecessor",type=Path)
    parser.add_argument("--campaign")
    parser.add_argument("--operation")
    parser.add_argument("--reason")
    parser.add_argument("--additional-measured-tokens",type=int)
    parser.add_argument("--confirm-terminated",action="store_true",help="operator verified no surviving provider process")
    args=parser.parse_args()
    base=args.base.resolve(strict=True)
    lock=os.open(base,os.O_RDONLY|os.O_DIRECTORY)
    try:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        for path in (args.interrupted,args.predecessor):
            if path.resolve(strict=True).parent.parent != base or path.name!="loop.db":
                raise ValueError("journals must belong to this campaign base")
        mode="rw" if args.confirm_terminated else "ro"
        with closing(sqlite3.connect((base/"codex-campaign.sqlite3").as_uri()+"?mode="+mode,uri=True)) as db:
            info=inspect(db,args.interrupted,args.predecessor)
            if args.confirm_terminated:
                if (args.campaign,args.operation)!=(info["campaign"],info["operation"]):
                    raise ValueError("explicit exact campaign and operation required")
                info["accounting"]=record(db,**info,reason=args.reason,allowance=args.additional_measured_tokens)
            print(json.dumps(info))
    finally:
        os.close(lock)


if __name__=="__main__":
    main()
