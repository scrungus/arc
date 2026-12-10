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
                    self.assertIn({"event":"item.completed","kind":"command_execution","exit_code":0,"output_status":"unregistered output omitted"},log["events"])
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

    def test_bound_handoff_survives_reopen_and_prelaunch_refusal(self):
        from arc_lab import launcher
        from campaigns.jev.handoff import compact
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"scope.db"
            db = sqlite3.connect(path)
            campaign,_=token_usage.campaign_scope(db,100)
            worker_result.start(db,"worker")
            text="Can’t patch.\nPlease inspect fixture."
            with db: db.execute("UPDATE worker_archives SET result_reason=?", (text,))
            packets = []
            def run(db, transport):
                c=dict(brief="fixture",filtered_sha256=bounded_loop.digest(b"fixture"), original_sha256="1"*64)
                return bounded_loop.run(sqlite3.connect(":memory:"),c,{},None,None,observe_planner=transport,
                                        campaign_db=db,campaign_id=campaign,token_limit=100,
                                        emergency_max_calls=1,prepare_packet=compact)
            def fail(packet,account):
                packets.append(packet)
                launcher.phase(db,account.operation_id,"launch_intent")
                launcher.phase(db,account.operation_id,"wrapper_exec_failed",2)
                raise OSError("fixture before Popen")
            with self.assertRaises(OSError): run(db,fail)
            self.assertEqual(worker_result.read(db,"worker")["handoff_state"],"queued")
            db.close()
            db=sqlite3.connect(path)
            def success(packet,account):
                packets.append(packet)
                return dict(choice="stop",prediction="fixture",rationale="fixture", alternatives="none"),dict(thread=account.operation_id,usage=dict(input_tokens=4,output_tokens=2))
            run(db,success)
            self.assertEqual(worker_result.read(db,"worker")["handoff_state"],"acknowledged")
            self.assertEqual(worker_result.read(db,"worker")["worker_reason"],text)
            run(db,success)
            self.assertEqual(["worker_results_as_untrusted_evidence" in p for p in packets],[True,True,False])
            self.assertEqual(token_usage.summary(db)["known_tokens"],12)
            saved=db.execute("SELECT packet FROM worker_handoffs WHERE state='acknowledged'").fetchone()[0]
            self.assertEqual(json.loads(saved), packets[1])
            with db: db.execute("UPDATE worker_archives SET delivered_to=NULL")
            def ambiguous(packet,account):
                launcher.phase(db,account.operation_id,"wrapper_started")
                raise TimeoutError()
            with self.assertRaises(TimeoutError): run(db,ambiguous)
            db.close()
            db=sqlite3.connect(path)
            worker_result.recover_prelaunch(db)
            self.assertEqual(worker_result.read(db,"worker")["handoff_state"],"pending")
            self.assertEqual(worker_result.deliver(db,"later"),[])
            self.assertEqual(token_usage.summary(db)["unknown_attempts"],1)
            db.close()

    def test_scoped_diagnostics_and_redaction(self):
        from arc_lab import check_diagnostics, dev_cpu
        hidden="secret-value-never-archive"
        msg=dict(reason="compiler-message",message=dict(code=dict(code="E0308"),rendered=hidden,spans=[dict(file_name="src/main.rs",line_start=12,is_primary=True)]))
        result=check_diagnostics.extract([json.dumps(msg),hidden])
        self.assertEqual(result["diagnostics"],["error[E0308] at src/main.rs:12"])
        self.assertTrue(result["output_omitted"])
        self.assertNotIn(hidden,json.dumps(result))
        text="cargo check failed [E0308 src/main.rs:12]"
        event=dict(type="item.completed",item=dict(type="mcp_tool_call",server="arc",tool="cargo_check",
                   result=dict(content=[dict(type="text",text=text)])))
        self.assertEqual(worker_result.project(bounded_loop.encode(event))["events"][0]["check_output"],text)
        event["item"]["result"]["content"][0]["text"]+=hidden
        self.assertNotIn(hidden,json.dumps(worker_result.project(bounded_loop.encode(event))))
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            name="arc-cpu-controller-fixed"
            def cmd(*args):
                if args[:2]==("get","job"): return json.dumps(dict(metadata=dict(uid="fixed")))
                if args[:2]==("get","pod"): return json.dumps(dict(metadata=dict(uid="pod",ownerReferences=[dict(kind="Job",name=name,uid="fixed",controller=True)])))
                return hidden+"\nRuntimeError: child failed"
            with patch.object(dev_cpu,"command",side_effect=cmd):dev_cpu.archive_check(root,name,"test")
            raw=(root/"check-log.json").read_text()
            self.assertIn("RuntimeError: child failed",raw)
            self.assertNotIn(hidden,raw)

    def test_pending_worker_reason_on_compact_successor(self):
        from campaigns.jev.handoff import compact
        key="worker:job-fixture"
        spec={"id":"job-fixture"}
        profile=selection("worker")
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp); path=base/"meter"
            db=sqlite3.connect(path)
            cid,_=token_usage.campaign_scope(db,100)
            c=dict(brief="fixture",filtered_sha256=bounded_loop.digest(b"fixture"),original_sha256="1"*64,role_profiles={"worker":profile})
            packets=[]
            def plan(packet):
                packets.append(packet)
                return dict(choice=key if len(packets)==1 else "stop",rationale="fixture",prediction="fixture",alternatives="stop"),dict(thread=str(len(packets)),usage=dict(input_tokens=1,output_tokens=1))
            def worker(k,t,p):
                state=base/"worker"
                state.mkdir()
                def invoke(packet,account,profile):
                    return {"reason":"One\ntwo"},dict(thread="worker",usage=dict(input_tokens=1,output_tokens=1),output_sha="a"*64)
                result=worker_task.run_task(state,db,100,profile,invoke,task="job-fixture",spec=spec)
                return result,dict(verdict=result["state"],archive_ref=result["archive_ref"])
            def tranche(name,contract):
                with sqlite3.connect(base/name) as local:
                    return bounded_loop.run(local,contract,{key:"fixture"},plan,None,
                        campaign_db=db,campaign_id=cid,token_limit=100,emergency_max_calls=1,
                        worker_catalog={"job-fixture":spec},catalog_pin="test",predicted_dispatch=worker,prepare_packet=compact)
            with patch("campaigns.jev.task_catalog.packet",return_value={"task":"test"}),patch("campaigns.jev.task_catalog.evaluate",side_effect=AssertionError):
                first=tranche("first",c)
                completed=tranche("second",dict(c,prior_report=first))
                self.assertEqual(tranche("second",dict(c,prior_report=first)),completed)
                db.close()
                db=sqlite3.connect(path)
                tranche("third",dict(c,prior_report=completed))
            self.assertEqual(len(packets),2)
            self.assertEqual(packets[1]["worker_results_as_untrusted_evidence"][0]["worker_reason"],"One\ntwo")
            self.assertEqual(token_usage.summary(db)["known_tokens"],6)
            db.close()

    def test_kubernetes_bridge_archives_before_delete(self):
        from arc_lab import dev_cpu
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); name="arc-cpu-controller-example"
            verified=False
            def cmd(*args):
                nonlocal verified
                if args[:2]==("get","pods"):
                    return json.dumps({"items":[{"metadata":{"name":"example"},"status":{"phase":"Running"}}]})
                if args[:2]==("get","job"):
                    return json.dumps({"metadata":{"uid":"job-uid"},"status":{"failed":1}})
                if args[:2]==("get","pod"):
                    return json.dumps({"metadata":{"uid":"pod-uid","ownerReferences":[{"kind":"Job","controller":True,"uid":"job-uid","name":name}]}})
                if args[0]=="logs": return "private fixture secret\nRuntimeError: child deadline"
                if args[0]=="delete":
                    log=(root/"check-log.json").read_text()
                    self.assertIn("RuntimeError: child deadline", log)
                    self.assertNotIn("secret", log)
                    verified=True
                    return ""
                raise AssertionError(args)
            with patch.object(dev_cpu,"command",side_effect=cmd),patch.object(dev_cpu.subprocess,"Popen") as proc:
                proc.return_value.poll.return_value=1
                dev_cpu.bridge(root,name)
            self.assertTrue(verified)
            self.assertTrue((root/"closed").exists())

    def test_fixed_cargo_pipeline_preserves_failure_and_diagnostic(self):
        import os
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/"vendor.tar").touch()
            podman=root/"podman"
            podman.write_text("""#!/bin/sh
if [ "$1" = inspect ]; then echo exited; exit 0; fi
echo '{"reason":"compiler-message","message":{"code":{"code":"E0308"},"spans":[{"is_primary":true,"file_name":"src/main.rs","line_start":8}],"rendered":"secret"}}'
echo secret >&2
exit 31
""")
            podman.chmod(0o755)
            runner=Path(__file__).resolve().parents[1]/"runner"
            result=subprocess.run(["bash","-c",'source "$src/snapshot-handoff"; tree_check'],
                env=dict(os.environ,src=str(runner),name="fixture",root=tmp,PATH=tmp+":"+os.environ["PATH"]),
                capture_output=True)
            self.assertEqual(result.returncode,31)
            log=json.loads((root/"check-log.json").read_bytes())
            self.assertEqual(log["diagnostics"],["error[E0308] at src/main.rs:8"])
            self.assertTrue(log["output_omitted"])
            self.assertNotIn("secret",json.dumps(log))
