"""Verify and finalize a stopped serial catalog invocation which returned no candidate."""
import argparse
from contextlib import ExitStack, closing
import fcntl
import json
import os
from pathlib import Path
import re
import sqlite3
from uuid import UUID
from arc_lab import token_usage, limit_policy
from arc_lab.bounded_loop import digest, encode
from .recover_worker import terminated


def reconcile(base, tranche, task, worker, journal_sha, apply=False):
    if not re.fullmatch(r"[A-Za-z0-9_-]+",tranche) or any(str(UUID(op))!=op for op in (worker,task)):
        raise ValueError("exact tranche and operation IDs required")
    state=base/tranche
    if state.is_symlink() or base.is_symlink():
        raise ValueError("unexpected state path")
    with ExitStack() as stack:
        fd=os.open(base,os.O_RDONLY|os.O_DIRECTORY)
        stack.callback(os.close,fd)
        lock=stack.enter_context((state/"lock").open())
        for h in (fd,lock):
            fcntl.flock(h,fcntl.LOCK_EX|fcntl.LOCK_NB)
        terminated()
        def connect(path):
            if path.is_symlink(): raise ValueError("unexpected ledger link")
            return stack.enter_context(closing(sqlite3.connect(path.as_uri()+("?mode=rw" if apply else "?mode=ro"),uri=True)))
        meter=connect(base/"codex-campaign.sqlite3")
        loop=connect(state/"loop.db")
        events=loop.execute("SELECT kind,payload,sha FROM loop_events ORDER BY id").fetchall()
        if any(digest(b)!=pin for _,b,pin in events):
            raise ValueError("tranche checksum mismatch")
        kinds=[k for k,_,_ in events]
        terminal = kinds[4:]
        if terminal and terminal[0]=="worker_failed": terminal=terminal[1:]
        if kinds[:4]!=["start","planner_reserved","decision","experiment_reserved"] or terminal not in ([],["finished"]):
            raise ValueError("unsupported or ambiguous tranche history")
        start,planned,decision,reserved=[json.loads(b) for _,b,_ in events[:4]]
        choice=reserved.get("choice","")
        if (planned.get("operation")!=task or reserved.get("task_id")!=task or decision["decision"]["choice"]!=choice
            or not re.fullmatch(r"worker:job-[a-z0-9-]{1,40}",choice)):
            raise ValueError("task selection mismatch")
        work=state/("delegated-"+choice[7:])
        path=work/"worker.jsonl"
        if work.is_symlink() or path.is_symlink() or set(work.iterdir())!={path}:
            raise ValueError("candidate or unexpected worker artifact present")
        data=path.read_bytes()
        if digest(data)!=journal_sha: raise ValueError("journal pin mismatch")
        entries=[json.loads(b) for b in data.splitlines()]
        if len(entries)!=2: raise ValueError("worker progressed beyond invocation or lacks terminal failure")
        admission,end=entries
        if (admission.get("operation")!=worker or admission.get("role")!="worker" or admission.get("task")!=choice[7:]
            or admission.get("catalog_sha256")!=start["commission"]["worker_catalog_sha256"]
            or not re.fullmatch("[a-f0-9]{64}",admission.get("task_sha256",""))):
            raise ValueError("worker binding mismatch")
        legacy=end==dict(state="failed",reason="Failure")
        if not legacy and (end.get("state")!="failed" or end.get("reason")!="invalid structured worker output"
            or end.get("task_id")!=task or end.get("operation")!=worker or not re.fullmatch("[a-f0-9]{64}",end.get("output_sha",""))):
            raise ValueError("unproven terminal failure")
        phases=meter.execute("SELECT phase,code FROM codex_launch_events WHERE operation=? ORDER BY id",(worker,)).fetchall()
        if [r[0] for r in phases] not in ([p,"launch_intent","wrapper_started","wrapper_exited"] for p in ("pinned_launcher_checked","inference_backend_ready")) or phases[-1][1]!=0:
            raise ValueError("successful process termination unproven")
        if meter.execute("SELECT campaign_id FROM campaign_scope").fetchone()!=(start["campaign_id"],):
            raise ValueError("campaign mismatch")
        if meter.execute("SELECT task_id FROM limit_task_operations WHERE operation=?",(worker,)).fetchone()!=(task,):
            raise ValueError("unlinked worker")
        totals=token_usage.summary(meter)
        if token_usage.receipt_waiver.blocks(totals):
            raise ValueError("unresolved usage")
        for op,role in ((task,"mastermind"),(worker,"worker")):
            row=meter.execute("""SELECT role,thread,input_total,output_total FROM codex_roles
                JOIN codex_attempts USING(operation) WHERE operation=?""",(op,)).fetchone()
            if not row or row[0]!=role or not row[1] or None in row[2:]:
                raise ValueError("missing settled receipt")
            if role=="mastermind":
                r=decision["receipt"]
                if row[1:]!=(r["thread"],*token_usage.counts(r["usage"])): raise ValueError("planner receipt mismatch")
        reason="settled invocation failed before returning any candidate" if legacy else end["reason"]
        failure=dict(task=task,choice=choice,worker=worker,journal_sha256=journal_sha,reason=reason)
        existing_failure=False
        if not legacy and token_usage.receipt_waiver.exists(meter,"worker_failures"):
            existing_failure=meter.execute("SELECT task,worker,choice,output_sha,journal_sha,reason FROM worker_failures WHERE task=?",(task,)).fetchone()==(
                task,worker,choice,end["output_sha"],journal_sha,reason)
        if "worker_failed" in kinds:
            marked=json.loads(events[4][1])
            if not existing_failure or marked!={"task_id":task,"worker":worker,"choice":choice,
                "output_sha":end["output_sha"],"journal_sha":journal_sha,"reason":reason}:
                raise ValueError("failure marker mismatch")
        old=None
        if token_usage.receipt_waiver.exists(meter,"unusable_worker_checkpoints"):
            old=meter.execute("SELECT report FROM unusable_worker_checkpoints WHERE task=?",(task,)).fetchone()
        if old:
            blob=old[0]
            if json.loads(blob)["failed_worker"]!=failure: raise ValueError("conflicting recovery")
        else:
            if not existing_failure and (terminal or limit_policy.active(meter)!=(task,) or meter.execute(
                "SELECT choice,evidence,closing_operation FROM limit_tasks WHERE id=? AND finished=0",(task,)
            ).fetchone()!=(choice,None,None)):
                raise ValueError("task not recoverable")
            blob=encode(dict(state="worker failed without candidate",campaign_id=start["campaign_id"],results=[],
                             experiments=0,planner_calls=1,last_decision=decision["decision"],codex_usage=totals,
                             failed_worker=failure,token_limit=start.get("token_limit"),token_limit_mode=limit_policy.mode(meter)))
        if terminal and events[-1][1]!=blob: raise ValueError("conflicting checkpoint")
        if apply and not old:
            with meter:
                meter.execute("BEGIN IMMEDIATE")
                meter.execute("CREATE TABLE IF NOT EXISTS unusable_worker_checkpoints(task TEXT PRIMARY KEY,worker TEXT UNIQUE,report BLOB NOT NULL)")
                if not existing_failure and meter.execute("UPDATE limit_tasks SET finished=1 WHERE id=? AND finished=0 AND evidence IS NULL AND closing_operation IS NULL",(task,)).rowcount!=1:
                    raise ValueError("task changed")
                meter.execute("INSERT INTO unusable_worker_checkpoints VALUES(?,?,?)",(task,worker,blob))
                meter.execute("INSERT INTO campaign_reports VALUES(?)",(digest(blob),))
        if apply and not terminal:
            with loop:
                loop.execute("INSERT INTO loop_events(kind,payload,sha) VALUES('finished',?,?)",(blob,digest(blob)))
        return dict(apply=apply,already_recorded=bool(old),checkpoint=digest(blob),**failure)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("base",type=Path)
    p.add_argument("tranche")
    p.add_argument("--task",required=True)
    p.add_argument("--worker",required=True)
    p.add_argument("--journal-sha256",required=True)
    p.add_argument("--apply",action="store_true")
    a=p.parse_args()
    print(json.dumps(reconcile(a.base.resolve(),a.tranche,a.task,a.worker,a.journal_sha256,a.apply)))
