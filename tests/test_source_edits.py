import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from http.server import HTTPServer
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from arc_lab import inference, limit_policy, source_edits, token_usage
from arc_lab.bounded_loop import WorkerRejected
from arc_lab.codex_inference import Codex
from arc_lab.role_profiles import selection
from campaigns.jev import worker_task
from test_role_profiles import Responses


class SourceEdits(unittest.TestCase):
    source='fn main() { println!("start"); }\n'
    path="src/main.rs"
    context=dict(path=path,source=source,base_sha256=hashlib.sha256(source.encode()).hexdigest(),
                 instructions=f"{source_edits.PREFIX}{path}). Preserve every other file.")

    def test_anchors_and_bounds(self):
        def apply(edits): return source_edits.apply(self.context,dict(path=self.path,edits=edits))
        with self.assertRaisesRegex(ValueError,"overlapping"):
            apply([dict(old="main",new="main2"),dict(old="main()",new="other()")])
        with self.assertRaisesRegex(ValueError,"missing_anchor"):
            apply([dict(old="n",new="N")])
        with self.assertRaisesRegex(ValueError,"source_size"):
            apply([dict(old="start",new="x"*32768)])

    def test_worker_transport(self):
        cli=shutil.which("codex")
        if not cli or hashlib.sha256(Path(cli).read_bytes()).hexdigest()!="fd23df981d9e8453e0ce40dd40017ea0d171bc46d78e47dde3ce793ee31d9d63":
            self.skipTest("requires pinned offline Codex CLI")
        root=Path(__file__).resolve().parents[1]
        schema=root/"runner/source-edits.schema.json"
        good=dict(path=self.path,edits=[dict(old="start",new="ready")])
        cases=[(good,None), (None,"malformed_json"), (dict(path=self.path,edits=[dict(old="start",new="start")]),"unchanged"),
               ({"unexpected":True},"wrong_fields"),(dict(good,path="../main.rs"),"outside_path"),
               (dict(path=self.path,edits=[dict(old="start",new="x"*16384)]),"envelope_size")]
        with tempfile.TemporaryDirectory() as tmp, HTTPServer(("127.0.0.1",0),Responses) as server:
            home=Path(tmp);server.routes=[]
            threading.Thread(target=server.serve_forever,daemon=True).start()
            seen=[]
            def transport(args,data,record,**kwargs):
                self.assertEqual(args[1:],["plan","--source-edits-v1"])
                self.assertNotIn("complete replacement",json.loads(data)["instructions"])
                return subprocess.run([cli,"-c",'model_provider="fixture"',"-c",'model_providers.fixture.name="fixture"',"-c",
                    f'model_providers.fixture.base_url="http://127.0.0.1:{server.server_port}/v1"',"-c",'model_providers.fixture.wire_api="responses"',
                    "exec","--output-schema",str(schema),"--sandbox","read-only","--json","--ephemeral","--skip-git-repo-check","-"],
                    input=data,env={"PATH":os.environ["PATH"],"HOME":tmp,"CODEX_HOME":tmp},cwd=tmp,capture_output=True,timeout=60)
            db=sqlite3.connect(":memory:");token_usage.campaign_scope(db,2000);limit_policy.configure(db,"soft",2000)
            def invoke(packet,account,profile):
                return inference.invoke(Codex(),inference.request_for(packet,profile,account.operation_id),account,profile)
            def evaluate(answer,state,spec):
                self.assertEqual(answer,dict(path=self.path,base_sha256=self.context["base_sha256"],source=self.source.replace("start","ready")))
                seen.append(state)
                return dict(verdict="passed",cases=1,evaluator="synthetic-source@1")
            for i,(answer,reason) in enumerate(cases):
                def respond(req):
                    self.assertEqual(req["text"]["format"]["schema"],json.loads(schema.read_bytes()))
                    return answer
                server.raw_output="{incomplete" if reason=="malformed_json" else None
                server.answer=respond
                state=home/str(i);state.mkdir()
                task=str(uuid4());token_usage.reserve(db,task,2000,profile=selection("mastermind"))
                token_usage.observe(db,task,task,dict(input_tokens=2,output_tokens=1))
                limit_policy.begin(db,task,"worker:job-fixture",None,2000)
                with patch("arc_lab.launcher.execute",side_effect=transport),patch("campaigns.jev.task_catalog.packet",return_value=self.context),patch("campaigns.jev.task_catalog.evaluate",side_effect=evaluate):
                    def run():return worker_task.run_task(state,db,2000,selection("worker"),invoke,task_id=task,task="job-fixture",spec={"id":"job-fixture"})
                    if reason:
                        with self.assertRaises(WorkerRejected) as ctx:run()
                        tail=json.loads((state/"worker.jsonl").read_text().splitlines()[-1])
                        self.assertEqual(tail["subtype"],reason)
                        for _ in range(2):limit_policy.reject_worker(db,task,"worker:job-fixture",*ctx.exception.audit)
                    else:
                        self.assertEqual(run()["artifact"]["verdict"],"passed")
                        limit_policy.verified(db,task,"done",2000)
                self.assertEqual(token_usage.summary(db),dict(known_tokens=(i+1)*51,unknown_attempts=0))
            self.assertEqual(len(seen),1)
            self.assertEqual(len(server.routes),len(cases))
            server.shutdown()
