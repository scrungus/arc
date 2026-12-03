import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch
from uuid import uuid4
from arc_lab import inference, token_usage, limit_policy
from arc_lab.bounded_loop import encode,digest,WorkerRejected
from arc_lab.codex_inference import Codex
from arc_lab.role_profiles import selection
from campaigns.jev import worker_task, recover_unusable


class Unusable(unittest.TestCase):
    def test_invalid_message_with_final_receipt(self):
        db=sqlite3.connect(":memory:")
        campaign,_=token_usage.campaign_scope(db,200);limit_policy.configure(db,"soft",200)
        task=str(uuid4());token_usage.reserve(db,task,200,profile=selection("mastermind"))
        token_usage.observe(db,task,"master",dict(input_tokens=2,output_tokens=3))
        limit_policy.begin(db,task,"worker:rank-key",None,200)
        events=[dict(type="thread.started",thread_id="worker"),dict(type="turn.started"),
                dict(type="item.completed",item=dict(type="agent_message",text="not json")),
                dict(type="turn.completed",usage=dict(input_tokens=5,output_tokens=4))]
        stdout=b"\n".join(encode(e) for e in events)
        def invoke(packet,account,role):
            return inference.invoke(Codex(),inference.request_for(packet,role,account.operation_id),account,role)
        with tempfile.TemporaryDirectory() as tmp,patch("arc_lab.launcher.execute",return_value=CompletedProcess([],0,stdout,b"")):
            state=Path(tmp)
            with self.assertRaises(WorkerRejected) as ctx:
                worker_task.run_task(state,db,200,selection("worker"),invoke,task_id=task)
            op,out,journal,reason=ctx.exception.audit
            self.assertEqual(out,digest(stdout))
            self.assertEqual(set(state.iterdir()),{state/"worker.jsonl"})
            self.assertEqual(limit_policy.reject_worker(db,task,"worker:rank-key",op,out,journal,reason),"failed")
            self.assertEqual(limit_policy.reject_worker(db,task,"worker:rank-key",op,out,journal,reason),"already failed")
            self.assertEqual(token_usage.summary(db),dict(known_tokens=14,unknown_attempts=0))

    def test_legacy_recovery(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(recover_unusable,"terminated") as ended:
            base=Path(tmp);state=base/"trial";work=state/"delegated-job-fixture";work.mkdir(parents=True)
            (state/"lock").touch()
            db=sqlite3.connect(base/"codex-campaign.sqlite3")
            campaign,_=token_usage.campaign_scope(db,200);limit_policy.configure(db,"soft",200)
            task,op=str(uuid4()),str(uuid4())
            key="worker:job-fixture"
            usage=dict(input_tokens=3,output_tokens=1)
            token_usage.reserve(db,task,200,profile=selection("mastermind"));token_usage.observe(db,task,"master",usage)
            limit_policy.begin(db,task,key,None,200)
            token_usage.reserve(db,op,200,profile=selection("worker"),task_id=task)
            j=sqlite3.connect(state/"loop.db");j.execute("create table loop_events(id integer primary key,kind,payload,sha)")
            for kind,value in [("start",dict(campaign_id=campaign,commission=dict(worker_catalog_sha256="c"*64))),
                               ("planner_reserved",dict(operation=task)),("decision",dict(decision=dict(choice=key),receipt=dict(thread="master",usage=usage))),
                               ("experiment_reserved",dict(choice=key,task_id=task))]:
                b=encode(value);j.execute("insert into loop_events values(NULL,?,?,?)",(kind,b,digest(b)))
            j.commit()
            journal=work/"worker.jsonl"
            journal.write_bytes(encode(dict(operation=op,role="worker",task="job-fixture",catalog_sha256="c"*64,task_sha256="b"*64))+b"\n"+encode(dict(state="failed",reason="Failure")))
            def act(apply):return recover_unusable.reconcile(base,"trial",task,op,digest(journal.read_bytes()),apply)
            from arc_lab.launcher import phase
            for tag in ["inference_backend_ready","launch_intent","wrapper_started","wrapper_exited"]:phase(db,op,tag,0 if tag=="wrapper_exited" else None)
            with self.assertRaisesRegex(ValueError,"unresolved"):act(True)
            token_usage.observe(db,op,"worker",usage)
            candidate=work/"candidate.patch";candidate.touch()
            with self.assertRaisesRegex(ValueError,"artifact"):act(True)
            candidate.unlink()
            ended.side_effect=ValueError("runner still present")
            with self.assertRaisesRegex(ValueError,"present"):act(True)
            ended.side_effect=None
            self.assertFalse(act(False)["apply"]);self.assertEqual(limit_policy.active(db),(task,))
            applied=act(True);self.assertEqual(act(True)["checkpoint"],applied["checkpoint"])
            self.assertIsNone(limit_policy.active(db))
            self.assertEqual(j.execute("select count(*) from loop_events where kind='finished'").fetchone(),(1,))
            self.assertEqual(token_usage.summary(db),dict(known_tokens=8,unknown_attempts=0))
