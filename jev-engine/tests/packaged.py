"""Verify the distributed ELF, with a deterministic test adapter and disposable DB."""
import hashlib
import json
from pathlib import Path
import signal
import os
import sqlite3
import subprocess
import tempfile
import time

with tempfile.TemporaryDirectory() as tmp:
    path=Path(tmp)/"test.sqlite";cmd=["/code/jev-engine",str(path)]
    def call(op,ok=True,**extra):
        r=subprocess.run(cmd,input=json.dumps(dict(scope="s",op=op,**extra)),capture_output=True,text=True)
        if not ok:
            assert r.returncode;return
        r.check_returncode();return json.loads(r.stdout)
    call("upsert",id="x",text="right")
    q=dict(id="x",query="left",predicate="supports")
    for context in ("fail","malformed"):
        call("decide",False,context=context,**q)
        assert call("explain",context=context,**q)["rows"][0]["cached"] is False
    assert call("decide",**q)["rows"][0]["answer"]["choice"]=="no"
    assert call("decide",**q)["hits"]==1
    current=call("explain",**q)["rows"][0]["key"]
    # Simulate a historical decision from a different scorer revision and
    # another output schema without running a different model or schema.
    pair=dict(left="left",right="right",predicate="supports",context=None,
              model="dd4bf88aa50bebb02e7a26fbebed14682befd037e3e89789ee22b9793f82d226",schema="choice-v1")
    def key(p):
        return hashlib.sha256(json.dumps(["s",p],separators=(",",":"),sort_keys=True).encode()).hexdigest()
    assert key(pair)==current
    for field in ("model","schema"):
        with sqlite3.connect(path) as db:
            assert db.execute("UPDATE relations SET k=? WHERE k=?",(key(dict(pair,**{field:"prior"})),current)).rowcount==1
        assert call("decide",**q)["calls"]==1
    call("upsert",id="reversed",text="left")
    assert call("decide",id="reversed",query="right",predicate="supports")["calls"]==1
    Path("/tmp/jev-fault-on").touch()
    p=subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,start_new_session=True,text=True)
    try:
        p.stdin.write(json.dumps(dict(scope="s",op="decide",context="interrupt",**q)));p.stdin.close()
        for _ in range(200):
            if Path("/tmp/jev-fault-started").exists():break
            time.sleep(0.02)
        else:raise RuntimeError("fixture did not reach in-flight write")
    finally:
        os.killpg(p.pid,signal.SIGKILL);p.wait()
    Path("/tmp/jev-fault-on").unlink()
    assert not call("explain",context="interrupt",**q)["rows"][0]["cached"]
    assert call("decide",context="interrupt",**q)["calls"]==1
    call("delete",id="reversed")
    assert [r["id"] for r in call("search",query="left",predicate="supports")["rows"]]==["x"]
    with sqlite3.connect(path) as db:assert db.execute("PRAGMA integrity_check").fetchone()==("ok",)
    print(json.dumps(dict(binary_sha256=hashlib.sha256(Path(cmd[0]).read_bytes()).hexdigest(),
        fixture="deterministic offline adapter",passed=["error unknown","malformed unknown","negative survives reopen",
        "old model fingerprint miss","old output schema miss","operand reversal miss","process group killed during write",
        "post-crash miss and retry","deletion visibility","sqlite integrity"])))
