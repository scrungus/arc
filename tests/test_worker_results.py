import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

from arc_lab import bounded_loop, inference, source_edits, token_usage, worker_result
from arc_lab.codex_inference import Codex
from arc_lab.role_profiles import selection
from campaigns.jev import worker_task


class WorkerResults(unittest.TestCase):
    def test_loop_archive_and_delivery(self):
        for outcome in ("patch", "reason", "empty"):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                scope = root / "scope.db"
                db = sqlite3.connect(scope)
                loop = sqlite3.connect(root / "loop.db")
                campaign, _ = token_usage.campaign_scope(db, 1000)
                key = "worker:job-fixture"
                path = "src/main.rs"
                text = "Missing fixture.\n  Please preserve spacing.  "
                context = dict(path=path, source="old", base_sha256=bounded_loop.digest(b"old"),
                               instructions=source_edits.PREFIX + path + "). Fixture.")
                value = {"path": path, "edits": [{"old":"old","new":"new"}]} if outcome=="patch" else {"reason":text if outcome=="reason" else " "}
                packets = []
                def plan(packet):
                    packets.append(packet)
                    choice = key if len(packets)==1 else ("review" if len(packets)==2 else "stop")
                    return dict(choice=choice,rationale="fixture",prediction="fixture",alternatives="stop"), dict(thread=str(len(packets)),usage=dict(input_tokens=1,output_tokens=1))
                events = [dict(type="thread.started", thread_id="worker"), dict(type="turn.started"),
                          dict(type="item.completed",item=dict(type="command_execution",exit_code=0,command="PRIVATE")),
                          dict(type="item.completed",item=dict(type="agent_message",text=json.dumps({"result":value}))),
                          dict(type="turn.completed",usage=dict(input_tokens=5,output_tokens=4))]
                def invoke(packet,account,role):
                    return inference.invoke(Codex(),inference.request_for(packet,role,account.operation_id),account,role)
                def grade(answer,*_):
                    self.assertEqual(answer["source"],"new")
                    return dict(verdict="passed",cases=1,evaluator="fixture")
                def dispatch(k,t,p):
                    state=root/"worker";state.mkdir()
                    result=worker_task.run_task(state,db,1000,selection("worker"),invoke,task="job-fixture",spec={"id":"job-fixture"},launch_check=lambda *_:None)
                    return result,dict(verdict=result["state"],archive_ref=result["operation"])
                with patch("arc_lab.launcher.execute",return_value=CompletedProcess([],0,b"\n".join(map(bounded_loop.encode,events)),b"PRIVATE")),patch("campaigns.jev.task_catalog.packet",return_value=context),patch("campaigns.jev.task_catalog.evaluate",side_effect=grade) as grader:
                    report=bounded_loop.run(loop,{}, {key:"fixture"}, plan,None,predicted_dispatch=dispatch,campaign_db=db,campaign_id=campaign,token_limit=1000,emergency_max_calls=3)
                self.assertEqual(grader.call_count,int(outcome=="patch"))
                self.assertEqual(sum("worker_results_as_untrusted_evidence" in p for p in packets),int(outcome=="reason"))
                if outcome=="reason":
                    self.assertEqual(packets[1]["worker_results_as_untrusted_evidence"][0]["worker_reason"],text)
                if outcome=="empty":
                    self.assertEqual(report["failed_worker"]["reason"],"invalid structured worker output")
                db.close()
                with sqlite3.connect(scope) as reopened:
                    op,=reopened.execute("SELECT operation FROM worker_archives").fetchone()
                    log=worker_result.read(reopened,op)
                    self.assertNotIn("PRIVATE",json.dumps(log))
                    self.assertIn({"event":"item.completed","kind":"command_execution","exit_code":0},log["events"])
                    self.assertEqual(worker_result.deliver(reopened,"later"),[])
                    self.assertEqual(token_usage.summary(reopened)["known_tokens"],9+len(packets)*2)
                loop.close()

    def test_commission_entrypoint(self):
        import contextlib
        import io
        import sys
        from campaigns.jev import commission
        explanation = "Fixture unavailable.\nPlease review the dependency."
        for value in ({"reason": explanation}, {"reason": ""}, {"path":"src/main.rs","guard":"valid fixture"}):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                packets = []
                def execute(args, data, record, **kwargs):
                    packet = json.loads(data)
                    if "task" in packet:
                        answer = value
                        identity = "worker"
                    else:
                        packets.append(packet)
                        answer = dict(choice="worker:jev-cli-arity" if len(packets)==1 else "stop",
                                      prediction="fixture", rationale="fixture", alternatives="stop")
                        identity = str(len(packets))
                    events=[dict(type="thread.started",thread_id=identity),dict(type="turn.started"),
                            dict(type="item.completed",item=dict(type="agent_message",text=json.dumps(answer))),
                            dict(type="turn.completed",usage=dict(input_tokens=4,output_tokens=2))]
                    return CompletedProcess([],0,b"\n".join(map(bounded_loop.encode,events)),b"")
                def evaluate(answer,state):
                    if answer.get("guard")!="valid fixture": raise ValueError("invalid Rust argument guard")
                    return dict(evaluator="fixture@1",verdict="passed",cases=1)
                with patch.object(sys,"argv",["commission",tmp,str(root/"state"),"--enable-worker-task","jev-cli-arity","--token-limit","100"]), patch.object(commission,"brief",return_value="Synthetic."), patch("arc_lab.launcher.probe"),patch("arc_lab.launcher.execute",side_effect=execute),patch("campaigns.jev.product_worker.packet",return_value={"task":"fixture"}),patch("campaigns.jev.product_worker.evaluate",side_effect=evaluate) as grade, contextlib.redirect_stdout(io.StringIO()):
                    commission.main()
                self.assertEqual(grade.call_count,int("guard" in value))
                messages=[e for packet in packets for e in packet.get("worker_results_as_untrusted_evidence",[])]
                self.assertEqual([e["worker_reason"] for e in messages],[explanation] if value.get("reason") else [])
                with sqlite3.connect(root/"codex-campaign.sqlite3") as db:
                    self.assertEqual(token_usage.summary(db)["known_tokens"],(len(packets)+1)*6)
                    self.assertEqual(db.execute("SELECT count(*) FROM worker_archives").fetchone()[0],1)

    def test_snapshot_cleanup_contract(self):
        from arc_lab import snapshot_run
        text="Cannot patch this.\nSecond line."
        for data,reply,expected in ((b"base",text,"reason"),(b"new",text,"wrong_fields"),
                                     (b"base"," ","wrong_fields"),(b"base",None,"unchanged")):
            with self.subTest(expected=expected),tempfile.TemporaryDirectory() as temp:
                root=Path(temp)
                events=[dict(type="thread.started",thread_id="worker"),dict(type="turn.started"),
                        dict(type="item.completed",item=dict(type="agent_message",text=json.dumps({"reason":reply}) if reply is not None else "done")),
                        dict(type="turn.completed",usage=dict(input_tokens=3,output_tokens=1))]
                output=root/"events"
                output.write_bytes(b"\n".join(map(bounded_loop.encode,events)))
                snapshot_run.record_exit(root,output,0)
                output.unlink()
                (root/"artifact").write_bytes(data)
                context=dict(path="src/main.rs",source="base",base_sha256=bounded_loop.digest(b"base"))
                if expected=="reason":
                    self.assertEqual(snapshot_run.outcome(root,context,True).value,{"reason":text})
                else:
                    with self.assertRaises(inference.Failure) as failed: snapshot_run.outcome(root,context,True)
                    self.assertEqual(failed.exception.subtype,expected)

    def test_archive_bounds_missing_partial_and_duplicate(self):
        with sqlite3.connect(":memory:") as db:
            worker_result.start(db,"op")
            self.assertEqual(worker_result.read(db,"op")["status"],"missing")
            event=bounded_loop.encode(dict(type="item.completed",item=dict(type="file_change",status="failed",changes=[{"path":"PRIVATE"}])))
            raw=b"bad json\n"+(event+b"\n")*260
            projection=worker_result.project(raw)
            worker_result.capture(db,"op",projection)
            worker_result.capture(db,"op",worker_result.project(b""))
            archived=worker_result.read(db,"op")
            self.assertEqual(archived["status"],"partial")
            self.assertEqual(len(archived["events"]),256)
            self.assertNotIn("PRIVATE",json.dumps(archived))
            self.assertEqual(worker_result.project(b"")["status"],"captured")
