"""Fixed adapter for the sandboxed Jev Rust engine. One JSON pair on stdin."""
import json
import sys
sys.path.insert(0, "/code")
from trial import http, valid

MANIFEST = "dd4bf88aa50bebb02e7a26fbebed14682befd037e3e89789ee22b9793f82d226"
p = json.load(sys.stdin)
if p["model"] != MANIFEST or p["schema"] != "choice-v1":
    raise ValueError("unregistered scorer")
case = f"LEFT: {p['left']}\nRIGHT: {p['right']}"
if p["context"] is not None:
    case += "\nCONTEXT: " + json.dumps(p["context"], sort_keys=True)
qs = {"r": {"type": "choice", "instructions": f"Using the stated facts, is it true that LEFT {p['predicate']} RIGHT?",
            "criteria": {"yes": "The statement is true.", "no": "The statement is false."}}}
r = http("/api/decide", {"model": "winnow:e4b", "state": case, "questions": qs, "keep_alive": "3m"})
b = r["body"]
if not valid(r,qs) or b.get("model") != "winnow:e4b" or b.get("routing") or b["usage"]["input_tokens"] <= 0:
    raise ValueError("incomplete or unexpected backend response")
print(json.dumps({"answer": b["answers"]["r"], "eval_ns": b["eval_duration"]}))
