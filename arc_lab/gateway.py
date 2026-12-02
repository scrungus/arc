"""Authenticated, campaign-scoped loopback job API for the mock target."""

import argparse
import hmac
import json
import os
import threading
import subprocess
from pathlib import Path
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .core import Lab, METHODS, pack

REGISTRY = json.loads(Path(__file__).with_name("capabilities.json").read_text())
OPERATIONS = tuple(REGISTRY["operations"])
if set(REGISTRY["methods"]) != set(METHODS) or any(REGISTRY["capabilities"].values()):
    raise ValueError("capability declaration exceeds the supported fixture policy")


def parameters(op):
    if op not in OPERATIONS:
        raise ValueError("unknown operation")
    fields = {}
    if op in ("check", "submit"):
        fields["method"] = {"type": "string", "enum": list(METHODS)}
    elif op in ("status", "cancel", "result"):
        fields["job"] = {"type": "string", "pattern": "^[a-f0-9]{64}$"}
    return {
        "type": "object",
        "properties": fields,
        "required": list(fields),
        "additionalProperties": False,
    }


def call(lab, c, op, params):
    schema = parameters(op)
    if not isinstance(params, dict) or set(params) != set(schema["required"]):
        raise ValueError("invalid capability arguments")
    if lab.manifest(c)["target"] != "mock":
        raise ValueError("target denied")
    if op == "usage":
        return lab.report(c)["usage"]
    if op in ("check", "submit"):
        if params["method"] not in METHODS:
            raise ValueError("method denied")
        return (
            lab.quote(c, params["method"], "mock")
            if op == "check"
            else {"job": lab.submit(c, params["method"], "mock")}
        )
    j = params["job"]
    if not isinstance(j, str) or not re.fullmatch("[0-9a-f]{64}", j):
        raise ValueError("invalid job ID")
    row = lab.job(j)
    if row["c"] != c:
        raise ValueError("job outside scope")
    if op == "cancel":
        lab.cancel(j)
        return lab.job(j)
    if op == "result":
        if row["state"] != "completed":
            raise ValueError("result unavailable")
        return {
            "job": j,
            "sha256": row["artifact"],
            "measurement": {
                k: v
                for k, v in json.loads(lab.read(row["artifact"])).items()
                if k in ("plan", "raw", "candidate_commit")
            },
            "decision": row["reason"],
        }
    return row


def server(home, c, token, port):
    if len(token) < 32:
        raise ValueError("a random token of at least 32 ASCII characters is required")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            self.connection.settimeout(3)
            if not hmac.compare_digest(
                self.headers.get("Authorization", "").encode(),
                ("Bearer " + token).encode(),
            ):
                self.send_error(403)
                return
            try:
                n = int(self.headers.get("Content-Length", "-1"))
                if not 0 <= n <= REGISTRY["input_limit_bytes"]:
                    raise ValueError("invalid body size")
                params = json.loads(self.rfile.read(n))
                lab = Lab(home)
                try:
                    data = call(lab, c, self.path.removeprefix("/v1/"), params)
                finally:
                    lab.db.close()
                raw = pack(data).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            except (ValueError, TypeError, KeyError):
                self.send_error(409, "operation denied or unavailable")

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("campaign")
    p.add_argument("--home", default=os.environ.get("ARC_HOME", ".arc"))
    p.add_argument("--port", type=int, default=8766)
    a = p.parse_args()
    api = server(a.home, a.campaign, os.environ["ARC_MOCK_TOKEN"], a.port)
    stop = threading.Event()

    def dispatch():
        lab = Lab(a.home)
        try:
            while not stop.wait(0.25):
                lab.recover()
                row = lab.db.execute(
                    "SELECT j.id FROM jobs j JOIN campaigns c ON c.id=j.c WHERE j.c=? AND j.target='mock' AND j.state='queued' AND c.state IN ('ready','running') ORDER BY j.created LIMIT 1",
                    (a.campaign,),
                ).fetchone()
                if row:
                    try:
                        lab.execute(row[0])
                    except (
                        ValueError,
                        OSError,
                        RuntimeError,
                        subprocess.SubprocessError,
                    ):
                        pass
        finally:
            lab.db.close()

    worker = threading.Thread(target=dispatch)
    worker.start()
    try:
        api.serve_forever()
    finally:
        stop.set()
        worker.join()
        api.server_close()


if __name__ == "__main__":
    main()
