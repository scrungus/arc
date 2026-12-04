"""Offline contract test using the exact producer source in a separate clean Git worktree."""
import base64
import copy
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from uuid import uuid4

runner=Path(sys.argv[1]).resolve()
release="6545f97aef682b14e20ff0239a01f1f4a4867f3c"
def git(*args):
    return subprocess.check_output(["git","-C",runner,*args],text=True).strip()
assert git("rev-parse","HEAD")==release and not git("status","--porcelain","--untracked-files=all")
sys.dont_write_bytecode=True
sys.path[:0]=[str(runner/"runner/checkout-fixture"),str(runner)]
import collect, scoped_job, fixture
import arc_lab
arc_lab.__path__.append(str(Path(__file__).resolve().parents[1]/"arc_lab"))
from arc_lab import k3s_bootstrap as adapter
op,job_uid,pod_uid=map(str,(uuid4(),uuid4(),uuid4()))
job=scoped_job.job(op)
job["metadata"]["uid"]=job_uid
name=job["metadata"]["name"]
job["status"]={"conditions":[{"type":"Complete","status":"True"}]}
owner=dict(name=name,kind="Job",uid=job_uid,controller=True)
def stopped(name):
    return dict(name=name,restartCount=0,state=dict(terminated=dict(exitCode=0)))
pod=dict(metadata=dict(name=name+"-abc",namespace="arc",uid=pod_uid,ownerReferences=[owner]),
         spec=copy.deepcopy(job["spec"]["template"]["spec"]),status=dict(phase="Succeeded",
         initContainerStatuses=[stopped("worker"),stopped("build")],containerStatuses=[stopped("collector")]))
binding=json.loads(pod["spec"]["containers"][0]["args"][1])
src=fixture.FINAL.encode()
logs=dict(collector=dict(version=1,binding=binding,sha256=hashlib.sha256(src).hexdigest(),
                         source_b64=base64.b64encode(src).decode()),
          issuer=dict(fixture=True,responses=4,input_tokens=40,output_tokens=8,diagnostic="E0308"),
          worker=dict(version=1,fixture=True,operation=op,pod_uid=pod_uid,container="worker",exit=0,
                      wall_usec=300,child_user_usec=12,child_system_usec=8,child_maxrss_kib=100,
                      events=[dict(type="thread.started",thread_id="fixture"),dict(type="turn.started"),
                              dict(type="turn.completed",usage=dict(input_tokens=40,output_tokens=8))]))
def api(method,path,body=None,**kw):
    if path.endswith("/selfsubjectreviews"): return dict(status=dict(userInfo=dict(username=collect.kube.CONTROLLER)))
    assert method=="GET"
    if path==collect.kube.JOBS+"/"+name: return job
    if "labelSelector" in path: return dict(items=[pod])
    if "/log?" in path: return logs[path.split("container=")[1].split("&")[0]]
    if "metrics.k8s.io" in path: raise RuntimeError("no sample")
    assert path.endswith("/"+pod["metadata"]["name"])
    return pod
db=sqlite3.connect(":memory:")
def run():
    return adapter.observe(db,operation=op,job_uid=job_uid,required=["private_input","live_provider","locked_build_test"],
                           producer=collect,scoped_job=scoped_job,request=api)
result=run()
assert result==run() and result["receipt"]["origin"]=="simulated_api"
assert result["activation"]=="blocked" and result["missing"]==["live_provider","locked_build_test","private_input"]
assert db.execute("SELECT count(*) FROM k3s_bootstrap_observations").fetchone()==(1,)
pod["status"]["initContainerStatuses"][1]["state"]["terminated"]["exitCode"]=1
assert run()["failure"]["stage"]=="independent_build"
pod["status"]["initContainerStatuses"][1]=stopped("build")
logs["collector"]["source_b64"]=base64.b64encode(b"worker says passed").decode()
assert run()["passed"]==[] and run()["activation"]=="blocked"
assert adapter.planner_evidence(db) is None
for reason,message,stage in [("ErrImagePull",b"","image_setup"),("",b"bwrap: AGENTS.md: Permission denied","worker_start"),
                             ("",b"apply_patch: bwrap: Operation not permitted","scoped_edit"),("worker failed",b"","unknown")]:
    assert adapter.failure(reason,message)["stage"]==stage
print("PASS pinned scoped collector, simulated API only; build/grade/owner path, replay, tamper and capability refusal")
