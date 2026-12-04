"""Explicit operator admission of one registered synthetic scoped fixture."""
import argparse
from contextlib import closing
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import sys

from arc_lab import k3s_bootstrap, patch_executor
from . import environment_review

FIXTURES=Path(__file__).resolve().parents[2]/"runner/checkout-fixture"


def run(base, source, operation, request=None):
    patch_executor.identity(operation)
    fd=os.open(base,os.O_RDONLY|os.O_DIRECTORY)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        with closing(environment_review.connect(base,source)) as db:
            # These are the pinned local fixture modules, outside the worker workspace.
            sys.path.insert(0,str(FIXTURES))
            try:
                import collect
                import scoped_job
            finally:
                sys.path.remove(str(FIXTURES))
            k3s_bootstrap.verify_producer(collect,scoped_job)
            api=request if request is not None else collect.kube.api
            with db:
                db.execute("CREATE TABLE IF NOT EXISTS scoped_dispatch (operation TEXT PRIMARY KEY, state TEXT NOT NULL)")
                try:
                    db.execute("INSERT INTO scoped_dispatch VALUES(?,'admitted')",(operation,))
                except sqlite3.IntegrityError:
                    raise ValueError("existing admission; reconcile without resubmitting") from None
                k3s_bootstrap.begin_attempt(db,operation,"controller_api" if api is collect.kube.api else "simulated_api",
                                            k3s_bootstrap.registered_pins(scoped_job))
            directory=base/"scoped-preflight"/operation
            directory.mkdir(parents=True,mode=0o700)
            def observe(job_uid,pod_uid):
                patch_executor.save(directory/"Pod.json",dict(job_uid=job_uid,pod_uid=pod_uid))
                result=k3s_bootstrap.observe(db,operation=operation,job_uid=job_uid,expected_pod_uid=pod_uid,
                    required=k3s_bootstrap.CAPABILITIES,producer=collect,scoped_job=scoped_job,request=api)
                # Record the verdict before allowing dispatcher's finally to delete the owned Job.
                patch_executor.save(directory/"observation.json",result)
                with db:
                    db.execute("UPDATE scoped_bootstrap_attempts SET outcome=? WHERE operation=?",
                               (json.dumps(result,sort_keys=True),operation))
                    db.execute("UPDATE scoped_dispatch SET state=? WHERE operation=?",
                               ("observed" if "receipt" in result else "blocked",operation))
                return result
            try:
                result=patch_executor._dispatch_job(scoped_job.job(operation),directory,api,observe)
                with db:
                    db.execute("UPDATE scoped_dispatch SET state=state||'_cleaned' WHERE operation=?",(operation,))
                return result
            except Exception:
                with db:
                    db.execute("UPDATE scoped_dispatch SET state='needs_reconciliation' WHERE operation=? AND state='admitted'",(operation,))
                raise
    finally:
        os.close(fd)


def main(argv):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base",type=Path)
    parser.add_argument("source_store",type=Path)
    parser.add_argument("operation")
    args=parser.parse_args(argv)
    print(json.dumps(run(args.base.resolve(),args.source_store.resolve(),args.operation)))
