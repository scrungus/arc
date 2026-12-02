import json
import socket
import subprocess
import sys
import time

sys.path.insert(0, "/code")
from trial import http, decide, valid


def run(inputs):
    if {name for _, name in socket.if_nameindex()} != {"lo"}:
        raise RuntimeError("unexpected network")
    server = subprocess.Popen(
        ["/opt/runtime/bin/ollaya", "serve"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(100):
            try:
                if http("/api/version")["status"] == 200:
                    break
            except OSError:
                pass
            time.sleep(0.1)
        else:
            raise RuntimeError("daemon startup deadline")
        results = []
        for case in inputs:
            predicate = f"LEFT {case['relation']} RIGHT"
            qs = {
                "r": {
                    "type": "choice",
                    "instructions": f"Using the stated facts, is it true that {predicate}?",
                    "criteria": {
                        "yes": "The statement is true.",
                        "no": "The statement is false.",
                    },
                }
            }
            response = decide(case["state"], qs)
            if (
                not valid(response, qs)
                or response["body"].get("usage", {}).get("input_tokens", 0) <= 0
            ):
                raise ValueError("incomplete or invalid decision")
            results.append(response["body"])
        return {"rows": results, "ps": http("/api/ps")["body"]["models"]}
    finally:
        server.terminate()
        try:
            server.wait(4)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()


if __name__ == "__main__":
    print(json.dumps(run(json.load(sys.stdin))))
