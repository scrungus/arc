"""Reconcile the legacy product validation failure without admitting any work."""
import argparse
from contextlib import ExitStack, closing
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from arc_lab import limit_policy, token_usage


def terminated():
    if list(Path("/tmp").glob("arc-product-live.*")):
        raise ValueError("product workspace still exists")
    names = subprocess.check_output(["podman", "ps", "-a", "--format", "{{.Names}}"], text=True, timeout=15)
    if any(s.startswith(("arc-jev-eval-", "arc-check-")) for s in names.splitlines()):
        raise ValueError("runner or evaluator container present")


def recover(base, expected):
    state = base / "metered-42-worker"
    if base.is_symlink() or state.is_symlink():
        raise ValueError("unexpected state path")
    with ExitStack() as stack:
        fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY)
        stack.callback(os.close, fd)
        lock = stack.enter_context((state / "lock").open("r"))
        for handle in (fd, lock):
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        terminated()
        work = state / "delegated-jev-cli-arity"
        data = (work / "worker.jsonl").read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if expected != digest or (work / "candidate.patch").exists():
            raise ValueError("legacy failure proof mismatch")
        admission, completed, failure = map(json.loads, data.splitlines())
        if failure != {"state": "failed", "reason": "ValueError"} or admission["task"] != "jev-cli-arity":
            raise ValueError("unexpected journal")
        tranche = stack.enter_context(closing(sqlite3.connect((state / "loop.db").as_uri()+"?mode=ro", uri=True)))
        events = {}
        for kind, blob, pin in tranche.execute("SELECT kind,payload,sha FROM loop_events ORDER BY id"):
            if kind in events or hashlib.sha256(blob).hexdigest() != pin:
                raise ValueError("invalid tranche history")
            events[kind] = json.loads(blob)
        if list(events) != ["start", "planner_reserved", "decision", "experiment_reserved"]:
            raise ValueError("unexpected tranche history")
        task = events["planner_reserved"]["operation"]
        choice = "worker:jev-cli-arity"
        reserved = events["experiment_reserved"]
        if reserved["task_id"] != task or reserved["choice"] != choice or events["decision"]["decision"]["choice"] != choice:
            raise ValueError("reservation mismatch")
        db = stack.enter_context(closing(sqlite3.connect((base / "codex-campaign.sqlite3").as_uri()+"?mode=rw", uri=True)))
        if db.execute("SELECT campaign_id FROM campaign_scope").fetchone() != (events["start"]["campaign_id"],):
            raise ValueError("campaign mismatch")
        for op, receipt in ((task, events["decision"]["receipt"]), (admission["operation"], completed["receipt"])):
            counts = token_usage.counts(receipt["usage"])
            if not counts or db.execute("SELECT thread,input_total,output_total FROM codex_attempts WHERE operation=?", (op,)).fetchone() != (receipt["thread"], *counts):
                raise ValueError("settled receipt mismatch")
        return limit_policy.reject_worker(db, task, choice, admission["operation"], completed["receipt"]["output_sha"],
                                          digest, "legacy validation rejection")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("base", type=Path)
    parser.add_argument("--journal-sha256", required=True)
    args = parser.parse_args()
    print(recover(args.base.resolve(), args.journal_sha256))
