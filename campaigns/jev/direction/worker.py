import hashlib
from pathlib import Path
import json
import socket
import subprocess
import sys
import time

sys.path.insert(0, "/code")
from trial import http, decide, valid


WINNOW = "winnow:e4b"
MANIFEST = "dd4bf88aa50bebb02e7a26fbebed14682befd037e3e89789ee22b9793f82d226"
WEIGHTS = "840e3f50e5a9c218727f44e121d1b37cc9e2c3b318c8eb422ba6ef2e27b618a2"


def question(case):
    predicate = f"LEFT {case['relation']} RIGHT"
    return {
        "r": {
            "type": "choice",
            "instructions": f"Using the stated facts, is it true that {predicate}?",
            "criteria": {
                "yes": "The statement is true.",
                "no": "The statement is false.",
            },
        }
    }


def infer(case, mode, model):
    qs = question(case)
    if mode in ("winnow", "laya", "replay"):
        response = http(
            "/api/decide",
            {
                "model": model,
                "state": case["state"],
                "questions": qs,
                "keep_alive": "3m",
            },
        )
        if response["body"].get("model") != model or response["body"].get("routing"):
            raise ValueError("unexpected model response identity or routing")
    else:
        response = decide(case["state"], qs)
    if (
        not valid(response, qs)
        or response["body"].get("usage", {}).get("input_tokens", 0) <= 0
    ):
        raise ValueError("incomplete or invalid decision")
    return response["body"]


def run(inputs, mode):
    model = "laya:en" if mode == "laya" else WINNOW
    if mode == "laya":
        manifest = Path("/models/manifests/ollaya.dev/library/laya/en").read_bytes()
        if (
            hashlib.sha256(manifest).hexdigest()
            != "c305a9276531a47000bf93559d2c94f1ed6cbb67055c9151084682dad7655e9d"
            or json.loads(manifest)["layers"][2]["digest"]
            != "sha256:891102d372688fc2a094dac56a384bc537b87c63f21f9f3dac0be2b7cbc8d86c"
        ):
            raise ValueError("Laya identity mismatch")
    if mode in ("winnow", "replay"):
        manifest = Path("/models/manifests/ollaya.dev/library/winnow/e4b").read_bytes()
        if (
            hashlib.sha256(manifest).hexdigest() != MANIFEST
            or json.loads(manifest)["layers"][0]["digest"] != "sha256:" + WEIGHTS
        ):
            raise ValueError("Winnow manifest or weights identity mismatch")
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
        if mode == "replay":
            from replay import measure

            raw = measure(
                lambda c: infer(c, mode, model),
                question,
                MANIFEST,
                "/cache",
                (inputs,) if isinstance(inputs, str) else ("overlap", "unique"),
            )
            raw["ps"] = http("/api/ps")["body"]["models"]
            return raw
        results = [infer(case, mode, model) for case in inputs]
        return {"rows": results, "ps": http("/api/ps")["body"]["models"]}
    finally:
        server.terminate()
        try:
            server.wait(4)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()


if __name__ == "__main__":
    print(
        json.dumps(
            run(json.load(sys.stdin), sys.argv[1] if len(sys.argv) > 1 else "decima")
        )
    )
