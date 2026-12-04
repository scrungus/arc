import base64
from contextlib import redirect_stdout
import copy
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from arc_lab import k3s_bootstrap, patch_executor
from campaigns.jev import commission, scoped_preflight


class ScopedDispatch(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base=Path(self.tmp.name)
        self.store=self.base/"accepted"
        self.progress=self.store/"campaign"/"progress.sqlite"
        self.progress.parent.mkdir(parents=True)
        self.progress.touch()
        with sqlite3.connect(self.base/"codex-campaign.sqlite3") as db:
            db.executescript("CREATE TABLE campaign_scope(singleton,campaign_id); INSERT INTO campaign_scope VALUES(1,'campaign'); CREATE TABLE accepted_source_store(singleton,directory)")
            db.execute("INSERT INTO accepted_source_store VALUES(1,?)",(str(self.store),))
        self.op,self.uid,self.puid=(str(uuid4()) for _ in range(3))
        self.created=self.deleted=self.reads=0
        self.mode="ok"

    def api(self,method,path,body=None,**kw):
        lock=os.open(self.base,os.O_RDONLY)
        try:
            with self.assertRaises(BlockingIOError): fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        finally: os.close(lock)
        if path.endswith("/selfsubjectreviews"): return dict(status=dict(userInfo=dict(username=patch_executor.CONTROLLER)))
        if method=="POST" and path==patch_executor.JOBS:
            self.created+=1
            self.job=copy.deepcopy(body)
            self.job["metadata"]["uid"]=self.uid
            self.job["status"]=dict(conditions=[dict(type="Complete",status="True")])
            self.name=body["metadata"]["name"]
            self.spec=body["spec"]["template"]["spec"]
            return self.job
        if method=="DELETE":
            self.assertEqual(body["preconditions"],{"uid":self.uid})
            with sqlite3.connect(self.progress) as db:
                if self.mode=="ok":
                    self.assertEqual(db.execute("SELECT state FROM scoped_dispatch").fetchone(),("observed",))
                    self.assertEqual(db.execute("SELECT count(*) FROM k3s_bootstrap_observations").fetchone(),(1,))
                    self.assertIsNone(k3s_bootstrap.planner_evidence(db))
            self.deleted+=1
            return {}
        if path==patch_executor.JOBS+"/"+self.name:
            return None if self.deleted else self.job
        if "metrics.k8s.io" in path: raise RuntimeError("missing scrape")
        def stopped(n):
            return dict(name=n,state=dict(terminated=dict(exitCode=0)),restartCount=0)
        pod=dict(metadata=dict(name=self.name+"-abc",uid=self.puid,namespace="arc",ownerReferences=[
            dict(kind="Job",name=self.name,uid=self.uid,controller=True)]),spec=self.spec,
            status=dict(phase="Succeeded",initContainerStatuses=[stopped("worker"),stopped("build")],containerStatuses=[stopped("collector")]))
        if "labelSelector" in path: return dict(items=[pod])
        if "/log?" not in path:
            self.reads+=1
            if self.mode=="replace" and self.reads==1: pod["metadata"]["uid"]="other"
            return pod
        if "container=worker" in path:
            return dict(version=1,fixture=True,operation=self.op,pod_uid=self.puid,container="worker",exit=0,
                        wall_usec=10,child_user_usec=1,child_system_usec=1,child_maxrss_kib=10,
                        events=[dict(type="thread.started",thread_id="test"),dict(type="turn.completed",usage=dict(input_tokens=40,output_tokens=8))])
        if "container=issuer" in path:
            return dict(fixture=True,responses=4,input_tokens=40,output_tokens=8,diagnostic="E0308")
        from fixture import FINAL
        source=FINAL.encode()
        return dict(version=1,binding=json.loads(self.spec["containers"][0]["args"][1]),source_b64=base64.b64encode(source).decode(),
                    sha256=hashlib.sha256(source).hexdigest())

    def invoke(self):
        run=scoped_preflight.run
        with patch.object(sys,"argv",["commission","scoped-k3s-preflight",str(self.base),str(self.store),self.op]),patch.object(
                scoped_preflight,"run",side_effect=lambda *args:run(*args,request=self.api)),redirect_stdout(io.StringIO()) as out:
            commission.main()
        return json.loads(out.getvalue())

    def test_commit_before_delete_replay_no_second_job(self):
        result=self.invoke()
        self.assertEqual(result["receipt"]["origin"],"simulated_api")
        self.assertEqual(result["activation"],"blocked")
        artifact=result["receipt"]["artifact"]
        from fixture import FINAL
        self.assertEqual(artifact,dict(transport="collector_pod_log",direction="outbound",
            payload_type="fixed_synthetic_rust_file",verified_payload_bytes=len(FINAL.encode()),max_encoded_frame_bytes=48000))
        self.assertIn("representative_patch_output",result["untested"])
        with self.assertRaisesRegex(ValueError,"existing admission"): self.invoke()
        self.assertEqual((self.created,self.deleted),(1,1))

    def test_replaced_pod_refused_but_owned_job_cleaned(self):
        self.mode="replace"
        with self.assertRaisesRegex(ValueError,"unbound"): self.invoke()
        self.assertEqual(self.deleted,1)

    def test_storage_failure_still_cleans(self):
        self.mode="storage"
        with sqlite3.connect(self.progress) as db:
            db.execute("CREATE TABLE k3s_bootstrap_observations (incompatible TEXT)")
        with self.assertRaises(sqlite3.DatabaseError): self.invoke()
        self.assertEqual(self.deleted,1)
