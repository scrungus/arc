"""A private one-use local slot attached to a preauthorized controller Job."""

import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
EVALUATOR = "integer-squares@1"


def template():
    from runner.developer import controller

    source = (
        Path(controller.__file__).read_text().split('if __name__ == "__main__":')[0]
    )
    source += (ROOT / "runner/developer/cpu.py").read_text()
    from runner.developer.render import job

    obj = job()
    obj["metadata"]["generateName"] = "arc-cpu-controller-"
    spec = obj["spec"]
    spec.update(activeDeadlineSeconds=420, ttlSecondsAfterFinished=90)
    container = spec["template"]["spec"]["containers"][0]
    container.update(stdin=True, stdinOnce=True, command=["python", "-I", "-c", source])
    return obj


def contract():
    return hashlib.sha256(
        json.dumps(
            [template(), EVALUATOR, 256 * 255 * 511 // 6], sort_keys=True
        ).encode()
    ).hexdigest()


def command(*args, **kwargs):
    return subprocess.run(
        ["kubectl", "--request-timeout=12s", "-n", "arc-controller", *args],
        text=True,
        capture_output=True,
        check=True,
        timeout=18,
        **kwargs,
    ).stdout.strip()


def setup(lab, jobs):
    if jobs != 1:
        raise ValueError("each developer CPU slot authorizes one job")
    slot = lab.home / "dev-cpu"
    slot.mkdir(mode=0o700, exist_ok=True)
    with (slot / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if (slot / "active").exists():
            old = Path((slot / "active").read_text())
            if (
                not (old / "closed").exists()
                and time.time() < float(old.name.split("-")[0]) + 450
            ):
                raise ValueError("an authorized slot already exists")
        run = slot / (str(int(time.time())) + "-" + uuid.uuid4().hex)
        run.mkdir(mode=0o700)
        name = command(
            "create",
            "-f",
            "-",
            "-o",
            "jsonpath={.metadata.name}",
            input=json.dumps(template()),
        )
        if not re.fullmatch(r"arc-cpu-controller-[a-z0-9]+", name):
            raise ValueError("unexpected controller name")
        (run / "authority").write_text(contract())
        (run / "controller").write_text(name)
        subprocess.Popen(
            [sys.executable, "-m", "arc_lab.dev_cpu", str(run), name],
            cwd=ROOT,
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        (slot / "active").write_text(str(run))
    for _ in range(60):
        if (run / "ready").exists():
            return {
                "environment": "dev-cpu",
                "evaluator": EVALUATOR,
                "slot": run.name,
                "jobs": 1,
            }
        if (run / "closed").exists():
            break
        time.sleep(1)
    raise ValueError("controller attachment unavailable; see dev-status")


def archive_check(run, name, pod):
    """Read only the fixed controller's bounded output before its exact Job is deleted."""
    log = {"operation":run.name, "status":"unavailable"}
    try:
        if not pod:
            return
        job = json.loads(command("get", "job", name, "-o", "json"))
        live = json.loads(command("get", "pod", pod, "-o", "json"))
        uid = job["metadata"]["uid"]
        owners = live["metadata"]["ownerReferences"]
        if not any(r.get("kind")=="Job" and r.get("name")==name and r.get("uid")==uid and r.get("controller") is True for r in owners):
            return
        raw = command("logs", pod, "-c", "check", "--limit-bytes=1024")
        log.update(status="unrecognized output omitted", job_uid=uid, pod_uid=live["metadata"]["uid"])
        if raw.splitlines()[-1:] in (["RuntimeError: child failed"], ["RuntimeError: child deadline"],
                                     ["RuntimeError: unverified child"], ["RuntimeError: invalid observation"]):
            log.update(status="partial", diagnostic=raw.splitlines()[-1])
        else:
            result = json.loads(raw)
            if isinstance(result,dict) and type(result.get("sum_squares")) is int and result["sum_squares"] == 5559680:
                log.update(status="captured", diagnostic="integer-squares stdout: 5559680")
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError):
        pass
    finally:
        path = run / "check-log.json"
        try:
            with path.open("x") as stream:
                json.dump(log, stream)
        except FileExistsError:
            pass


def bridge(run, name):
    # Operator process with a fixed pod and fixed stream; no caller-controlled
    # command, target, Kubernetes API forwarding, or inherited client input.
    proc = None
    pod = None
    try:
        deadline = time.monotonic() + 320
        while time.monotonic() < deadline:
            pods = json.loads(
                command("get", "pods", "-l", "job-name=" + name, "-o", "json")
            )["items"]
            if len(pods) == 1 and pods[0]["status"]["phase"] == "Running":
                pod = pods[0]["metadata"]["name"]
                break
            time.sleep(1)
        else:
            raise ValueError("controller startup deadline")
        with (run / "stream").open("wb") as output:
            proc = subprocess.Popen(
                ["kubectl", "-n", "arc-controller", "attach", "-i", pod, "-c", "check"],
                stdin=subprocess.PIPE,
                stdout=output,
                stderr=subprocess.DEVNULL,
            )
            (run / "ready").touch()
            sent = False
            while proc.poll() is None and time.monotonic() < deadline:
                if (run / "cancel").exists():
                    proc.stdin.write(b"cancel\n")
                    proc.stdin.flush()
                    break
                if not sent and (run / "request").exists():
                    proc.stdin.write(b"run-v1\n")
                    proc.stdin.flush()
                    sent = True
                time.sleep(0.25)
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.terminate()
        # The independent API status and persisted controller log survive attachment loss.
        for _ in range(15):
            state = json.loads(command("get", "job", name, "-o", "json")).get(
                "status", {}
            )
            if state.get("succeeded"):
                raw = command("logs", pod, "-c", "check", "--limit-bytes=1024")
                evidence = json.loads(raw)
                tmp = run / "observed.tmp"
                if (set(evidence) != {"sum_squares","uid","child"}
                        or type(evidence["sum_squares"]) is not int
                        or not re.fullmatch(r"arc-cpu-[a-z0-9]{1,16}", evidence["child"])
                        or not re.fullmatch(r"[a-f0-9-]{36}", evidence["uid"])):
                    raise ValueError("invalid controller observation")
                tmp.write_text(json.dumps(evidence))
                tmp.replace(run / "observed")
                break
            if state.get("failed"):
                break
            time.sleep(1)
    finally:
        if proc and proc.poll() is None:
            proc.terminate()
        try:
            try:
                archive_check(run, name, pod)
            finally:
                command("delete", "job", name, "--cascade=background", "--wait=false",
                        "--ignore-not-found")
        finally:
            (run / "closed").touch()


def status(lab, cancel=False):
    run = Path((lab.home / "dev-cpu/active").read_text())
    return inspect_slot(lab, run, cancel)


def inspect_slot(lab, run, cancel=False):
    if cancel:
        (run / "cancel").touch()
    if (run / "observed").exists():
        raw = (run / "observed").read_bytes()
        e = json.loads(raw)
        if (
            type(e.get("sum_squares")) is not int
            or e["sum_squares"] != 256 * 255 * 511 // 6
        ):
            raise ValueError("independent integer reference gate failed")
        evidence = {
            "measurement": e,
            "authority": (run / "authority").read_text(),
            "evaluator": EVALUATOR,
            "prompt": (run / "request").read_text(),
        }
        return {
            "state": "completed",
            "attempt": run.name,
            "evidence": lab.blob(json.dumps(evidence, sort_keys=True).encode()),
            **e,
        }
    ended = (run / "closed").exists() or time.time() > int(run.name.split("-")[0]) + 450
    return {"attempt": run.name, "state": "unverified" if ended else "pending"}


def job(lab, prompt, evaluator):
    if evaluator != EVALUATOR or not prompt.strip() or len(prompt.encode()) > 65536:
        raise ValueError("expected a brief and the registered integer evaluator")
    slot = lab.home / "dev-cpu"
    with (slot / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        run = Path((slot / "active").read_text())
        request = run / "request"
        if (run / "authority").read_text() != contract():
            raise ValueError("operator reapproval required")
        if request.exists():
            if request.read_text() != prompt:
                raise ValueError("slot already consumed")
        else:
            if (
                (run / "closed").exists()
                or not (run / "ready").exists()
                or (run / "cancel").exists()
                or time.time() > int(run.name.split("-")[0]) + 295
            ):
                raise ValueError("no live authorized slot")
            temp = run / "request.tmp"
            temp.write_text(prompt)
            temp.replace(request)
    for _ in range(90):
        result = inspect_slot(lab, run)
        if result["state"] != "pending":
            return result
        time.sleep(1)
    return inspect_slot(lab, run)


if __name__ == "__main__":
    bridge(Path(sys.argv[1]), sys.argv[2])
