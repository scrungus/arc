from http.client import HTTPConnection
import json
import math

def http(path, payload=None):
    c = HTTPConnection("127.0.0.1", 11435, timeout=35)
    try:
        c.request(
            "POST" if payload is not None else "GET",
            path,
            json.dumps(payload) if payload is not None else None,
            {"Content-Type": "application/json"},
        )
        r = c.getresponse()
        return {"status": r.status, "body": json.loads(r.read(262144))}
    finally:
        c.close()

def valid(r, qs):
    if r["status"] != 200:
        return False
    b = r["body"]
    if (
        b.get("done_reason") != "decide"
        or b.get("state_truncated") is not False
        or set(b.get("answers", {})) != set(qs)
    ):
        return False
    for key, q in qs.items():
        a = b["answers"][key]
        p = a.get("probabilities", {})
        if (
            a.get("type") != "choice"
            or a.get("choice") not in q["criteria"]
            or set(p) != set(q["criteria"])
        ):
            return False
        if not all(
            type(v) in (float, int) and math.isfinite(v) and 0 <= v <= 1
            for v in p.values()
        ):
            return False
    return True
