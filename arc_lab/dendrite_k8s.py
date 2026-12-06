"""Submit durable EXP-09 GPU attempts and collect independent scoring evidence."""

import base64
import gzip
import hashlib
import io
import json
import secrets
import subprocess
import tarfile
from pathlib import Path

from . import dendrite, gpu
from .core import pack, revision

POD = Path(__file__).with_name("dendrite_pod.py")
NAMESPACE = "arc-exp09"
LOG_LIMIT = 16 * 1024 * 1024



class ExperimentCluster(gpu.Cluster):
    namespace = NAMESPACE


def encode(data):
    return base64.b64encode(data).decode()


def archive_source(repo, commit):
    data = subprocess.check_output([
        "git", "-C", str(repo), "archive", "--format=tar.gz", commit,
        "core", "environment", "experiments", "nodes",
    ])
    if len(data) > 90_000:
        raise ValueError("source archive exceeds inline Kubernetes staging capacity")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        if any(not (member.isfile() or member.isdir()) for member in archive.getmembers()):
            raise ValueError("nonregular EXP-09 source archive entry")
    return encode(data)


def template(name, image, manifest, sources):
    job = gpu.template(name, image)
    job["metadata"]["namespace"] = NAMESPACE
    job["spec"]["activeDeadlineSeconds"] = manifest["deadline"]
    pod = job["spec"]["template"]["spec"]
    pod["volumes"] = [{"name": "scratch", "emptyDir": {"sizeLimit": "128Mi"}}]
    container = pod["containers"][0]
    for resources in container["resources"].values():
        resources["memory"] = "2Gi"
    if manifest["device"] == "cpu":
        pod["runtimeClassName"] = "crun"
        for resources in container["resources"].values():
            del resources[gpu.RESOURCE]
    container["command"] = ["python3", "-I", "-B", "-c", POD.read_text()]
    container["volumeMounts"] = [{"name": "scratch", "mountPath": "/tmp"}]
    container["env"] = [
        {"name": name, "value": value}
        for name, value in {
            "HOME": "/tmp",
            "ARC_EXP09_CONFIGS": pack(manifest["configs"]),
            "ARC_EXP09_WORKER": encode(dendrite.WORKER.read_bytes()),
            **({"NVIDIA_VISIBLE_DEVICES": "void"} if manifest["device"] == "cpu" else {}),
            **sources,
        }.items()
    ]
    return job


def table(lab):
    lab.db.execute("""CREATE TABLE IF NOT EXISTS dendrite_gpu_attempts (
        name TEXT PRIMARY KEY, manifest TEXT NOT NULL, state TEXT NOT NULL, evidence TEXT
    )""")


def submit(lab, args):
    args.timeout = args.deadline
    repo, baseline, candidate, configs = dendrite.inputs(args)
    if len(configs) > 20 or not 120 <= args.deadline <= 86400:
        raise ValueError("request at most ten seeds and a deadline between 120 and 86400 seconds")
    sources = {"ARC_EXP09_BASELINE": archive_source(repo, baseline)}
    if candidate:
        sources["ARC_EXP09_CANDIDATE"] = archive_source(repo, candidate)
    cluster = ExperimentCluster(args.kubeconfig)
    cluster.preflight()
    name = "arc-" + secrets.token_hex(8)
    manifest = {
        "image": args.image, "profile": args.profile, "deadline": args.deadline,
        "device": args.device,
        "baseline_commit": baseline, "candidate_commit": candidate,
        "configs": configs, "arc_revision": revision(),
        "pod_source": lab.blob(POD.read_bytes()),
        "source_archives": {key: lab.blob(base64.b64decode(value)) for key, value in sources.items()},
        "scorer": lab.blob(Path(dendrite.__file__).read_bytes()),
        "worker": lab.blob(dendrite.WORKER.read_bytes()),
    }
    spec = template(name, args.image, manifest, sources)
    body = pack(spec).encode()
    manifest["job_spec_sha256"] = hashlib.sha256(body).hexdigest()
    cluster.call("create", "-f", "-", "--dry-run=server", "-o", "name", body=body)
    table(lab)
    with lab.tx():
        if lab.db.execute(
            "SELECT 1 FROM dendrite_gpu_attempts WHERE state IN ('submitting','submitted')"
        ).fetchone():
            raise ValueError("an EXP-09 GPU attempt is already active in this ARC home")
        lab.db.execute("INSERT INTO dendrite_gpu_attempts VALUES (?, ?, 'submitting', NULL)",
                       (name, pack(manifest)))
    try:
        cluster.call("create", "-f", "-", "-o", "name", body=body)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise ValueError(f"submission unresolved; check dendrite-k8s-status {name}") from exc
    lab.db.execute("UPDATE dendrite_gpu_attempts SET state='submitted' WHERE name=?", (name,))
    return {"attempt": name, "state": "submitted"}


def collect(lab, manifest, raw):
    expected_keys = {
        (arm, index)
        for arm in ("BASELINE", "CANDIDATE")
        if arm == "BASELINE" or manifest["candidate_commit"]
        for index in range(len(manifest["configs"]))
    }
    results = {}
    log = lab.blob(raw)
    for line in raw.splitlines():
        if not line.startswith(b"ARC_EXP09_RESULT "):
            continue
        _, arm, index, payload = line.split(maxsplit=3)
        key = arm.decode(), int(index)
        if key not in expected_keys or key in results:
            raise ValueError("duplicate or unexpected GPU measurement")
        with gzip.GzipFile(fileobj=io.BytesIO(base64.b64decode(payload, validate=True))) as stream:
            data = stream.read(2_000_001)
        if len(data) > 2_000_000:
            raise ValueError("GPU measurement exceeds per-run limit")
        results[key] = dendrite.record(lab, manifest["configs"][key[1]], data, log)
    if results.keys() != expected_keys:
        raise ValueError("GPU job logs omit required EXP-09 measurements")
    return results


def status(lab, args):
    table(lab)
    row = lab.db.execute("SELECT * FROM dendrite_gpu_attempts WHERE name=?", (args.attempt,)).fetchone()
    if not row:
        raise ValueError("unknown DENDRITE GPU attempt")
    if row["state"] in ("failed", "completed"):
        return {"attempt": args.attempt, "state": row["state"], "evidence": row["evidence"]}
    manifest = json.loads(row["manifest"])
    if (lab.blob(Path(dendrite.__file__).read_bytes()) != manifest["scorer"]
            or lab.blob(dendrite.WORKER.read_bytes()) != manifest["worker"]):
        raise ValueError("collect using the scorer and worker version that submitted this job")
    cluster = ExperimentCluster(args.kubeconfig)
    cluster.preflight()
    obj = json.loads(cluster.call("get", "job", args.attempt, "-o", "json"))
    if (obj["metadata"].get("labels", {}).get("arc-attempt") != args.attempt
            or obj["spec"]["template"]["spec"]["containers"][0]["image"] != manifest["image"]):
        raise ValueError("Kubernetes job identity mismatch")
    conditions = {c["type"] for c in obj.get("status", {}).get("conditions", [])
                  if c["status"] == "True"}
    if not conditions & {"Failed", "Complete"}:
        return {"attempt": args.attempt, "state": "submitted"}
    if "Failed" in conditions:
        pods = json.loads(cluster.call("get", "pods", "-l",
                                       "batch.kubernetes.io/job-name=" + args.attempt, "-o", "json"))
        try:
            raw = cluster.call("logs", "job/" + args.attempt, "-c", "experiment",
                               f"--limit-bytes={LOG_LIMIT}", timeout=20)
        except (ValueError, subprocess.SubprocessError):
            raw = b""
        failure = {
            "job": args.attempt,
            "conditions": obj.get("status", {}).get("conditions", []),
            "pods": [pod.get("status", {}) for pod in pods["items"]],
            "log": lab.blob(raw),
        }
        state, evidence = "failed", lab.blob(pack(failure).encode())
    else:
        raw = cluster.call("logs", "job/" + args.attempt, "-c", "experiment",
                           f"--limit-bytes={LOG_LIMIT}", timeout=20)
        results = collect(lab, manifest, raw)
        before = [results["BASELINE", i] for i in range(len(manifest["configs"]))]
        after = ([results["CANDIDATE", i] for i in range(len(manifest["configs"]))]
                 if manifest["candidate_commit"] else None)
        report = dendrite.save_report(
            lab, manifest["profile"], manifest["baseline_commit"], manifest["candidate_commit"],
            before, after, {"kind": "kubernetes", "job": args.attempt, **manifest},
        )
        state, evidence = "completed", report["evidence"]
    lab.db.execute("UPDATE dendrite_gpu_attempts SET state=?, evidence=? WHERE name=?",
                   (state, evidence, args.attempt))
    return {"attempt": args.attempt, "state": state, "evidence": evidence}
