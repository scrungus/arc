"""Offline fault-injection adapter used only in the network-disabled test container."""
import json
from pathlib import Path
import sys
import time
p=json.load(sys.stdin)
if p["context"]=="fail":
    raise SystemExit(1)
if p["context"]=="malformed":
    print('{"answer":null}');raise SystemExit
if p["context"]=="interrupt" and Path("/tmp/jev-fault-on").exists():
    Path("/tmp/jev-fault-started").touch()
    time.sleep(10)
print(json.dumps({"answer":{"type":"choice","choice":"no","probabilities":{"yes":0.1,"no":0.9}},"eval_ns":1}))
