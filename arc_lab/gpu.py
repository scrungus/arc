"""Fixed synthetic CUDA diagnostic. All kubectl invocations use operator-owned configuration."""

import json
import re
import subprocess
from pathlib import Path

from .executor import validate_image

NS = "arc-jobs"
RESOURCE = "nvidia.com/gpu"
PROGRAM = """import json, torch
a = torch.arange(256, dtype=torch.int64, device="cuda")
print(json.dumps({"sum_squares": (a*a).sum().item()}))
"""


def template(name, image):
    if not re.fullmatch(r"arc-[0-9a-f]{16}", name):
        raise ValueError("invalid ARC job id")
    validate_image(image)
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": name, "namespace": NS, "labels": {"arc-attempt": name}},
        "spec": {
            "activeDeadlineSeconds": 90,
            "ttlSecondsAfterFinished": 86400,
            "backoffLimit": 0,
            "template": {
                "spec": {
                    "runtimeClassName": "nvidia",
                    "restartPolicy": "Never",
                    "serviceAccountName": "arc-experiment",
                    "automountServiceAccountToken": False,
                    "enableServiceLinks": False,
                    "terminationGracePeriodSeconds": 5,
                    "securityContext": {
                        "runAsNonRoot": True,
                        "runAsUser": 65532,
                        "seccompProfile": {"type": "RuntimeDefault"},
                    },
                    "containers": [
                        {
                            "name": "experiment",
                            "image": image,
                            "command": ["python3", "-I", "-B", "-c", PROGRAM],
                            "env": [{"name": "HOME", "value": "/nonexistent"}],
                            "resources": {
                                "limits": {"cpu": "1", "memory": "1Gi", RESOURCE: "1"},
                                "requests": {
                                    "cpu": "1",
                                    "memory": "1Gi",
                                    RESOURCE: "1",
                                },
                            },
                            "securityContext": {
                                "allowPrivilegeEscalation": False,
                                "readOnlyRootFilesystem": True,
                                "capabilities": {"drop": ["ALL"]},
                            },
                        }
                    ],
                }
            },
        },
    }


class Cluster:
    namespace = NS

    def __init__(self, config):
        self.config = str(Path(config).resolve(strict=True))

    def call(self, *args, body=None, timeout=12):
        proc = subprocess.run(
            [
                "kubectl",
                "--kubeconfig",
                self.config,
                "-n",
                self.namespace,
                "--request-timeout=8s",
                *args,
            ],
            input=body,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        if proc.returncode:
            raise ValueError("scoped Kubernetes request failed: " + args[0])
        return proc.stdout

    def preflight(self):
        identity = json.loads(self.call("auth", "whoami", "-o", "json"))
        if (
            identity["status"]["userInfo"]["username"]
            != f"system:serviceaccount:{self.namespace}:arc-dispatch"
        ):
            raise ValueError("dedicated arc-dispatch identity required")
        quota = json.loads(self.call("get", "resourcequota", "arc-limit", "-o", "json"))
        if quota["status"]["hard"].get("requests." + RESOURCE) != "1":
            raise ValueError("one-slot GPU quota required")
        policies = json.loads(self.call("get", "networkpolicy", "-o", "json"))["items"]
        if len(policies) != 1 or policies[0]["spec"] != {
            "podSelector": {},
            "policyTypes": ["Ingress", "Egress"],
        }:
            raise ValueError("dedicated namespace requires deny-all network policy")

    def create(self, name, image, dry=False):
        self.preflight()
        args = ["create", "-f", "-", "-o", "name"]
        if dry:
            args.append("--dry-run=server")
        self.call(*args, body=json.dumps(template(name, image)).encode())

    def result(self, name, image):
        expected = template(name, image)
        job = json.loads(self.call("get", "job", name, "-o", "json"))
        if (
            job["spec"]["template"]["spec"]["containers"][0]["image"]
            != expected["spec"]["template"]["spec"]["containers"][0]["image"]
        ):
            raise ValueError("unexpected worker image")
        if not any(
            c["type"] == "Complete" and c["status"] == "True"
            for c in job.get("status", {}).get("conditions", [])
        ):
            raise ValueError("job completion unverified")
        result = json.loads(
            self.call("logs", "job/" + name, "-c", "experiment", "--limit-bytes=512")
        )
        if result != {"sum_squares": sum(i * i for i in range(256))}:
            raise ValueError("independent result gate failed")
        return result


def tables(lab):
    lab.db.execute("""CREATE TABLE IF NOT EXISTS gpu_profile (
        id INTEGER PRIMARY KEY CHECK(id=1), config TEXT, image TEXT, allowance INTEGER)""")
    lab.db.execute("""CREATE TABLE IF NOT EXISTS gpu_attempts (
        name TEXT PRIMARY KEY, prompt TEXT, image TEXT, gate TEXT, state TEXT, evidence TEXT)""")


def setup_gpu(lab, config, image, allowance):
    if not 1 <= allowance <= 100:
        raise ValueError("GPU job allowance must be 1–100")
    cluster = Cluster(config)
    cluster.create("arc-0000000000000000", image, dry=True)
    tables(lab)
    with lab.tx():
        lab.db.execute(
            "INSERT OR IGNORE INTO gpu_profile VALUES(1,?,?,?)",
            (cluster.config, image, allowance),
        )
        if tuple(
            lab.db.execute("SELECT config,image,allowance FROM gpu_profile").fetchone()
        ) != (cluster.config, image, allowance):
            raise ValueError("existing GPU environment differs")
    return {
        "environment": "gpu",
        "evaluator": "cuda-squares@1",
        "server_dry_run": "passed",
    }


def submit_gpu(lab, prompt, evaluator):
    import hashlib
    import secrets

    if (
        evaluator != "cuda-squares@1"
        or not prompt.strip()
        or len(prompt.encode()) > 65536
    ):
        raise ValueError("GPU requires a bounded prompt and cuda-squares@1")
    tables(lab)
    name = "arc-" + secrets.token_hex(8)
    with lab.tx():
        profile = lab.db.execute(
            "SELECT config,image,allowance FROM gpu_profile"
        ).fetchone()
        if not profile:
            raise ValueError("GPU environment needs operator setup")
        if lab.db.execute(
            "SELECT 1 FROM gpu_attempts WHERE state IN ('submitted','unresolved','submitting')"
        ).fetchone():
            raise ValueError("one GPU attempt already reserved")
        if (
            lab.db.execute("SELECT count(*) FROM gpu_attempts").fetchone()[0]
            >= profile[2]
        ):
            raise ValueError("GPU allowance exhausted")
        lab.db.execute(
            "INSERT INTO gpu_attempts VALUES(?,?,?,?,?,NULL)",
            (
                name,
                prompt,
                profile[1],
                hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                "submitting",
            ),
        )
    try:
        Cluster(profile[0]).create(name, profile[1])
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        lab.db.execute(
            "UPDATE gpu_attempts SET state='unresolved' WHERE name=?", (name,)
        )
        raise ValueError(
            f"GPU submission unresolved; inspect gpu-status {name}; no retry"
        ) from error
    lab.db.execute("UPDATE gpu_attempts SET state='submitted' WHERE name=?", (name,))
    return {"attempt": name, "state": "submitted"}


def inspect_gpu(lab, name, cancel=False):
    import hashlib

    tables(lab)
    row = lab.db.execute(
        "SELECT image,gate,state,evidence FROM gpu_attempts WHERE name=?", (name,)
    ).fetchone()
    if not row:
        raise ValueError("unknown GPU attempt")
    if row[2] in ("completed", "cancelled", "failed"):
        return {"attempt": name, "state": row[2], "evidence": row[3]}
    if row[1] != hashlib.sha256(Path(__file__).read_bytes()).hexdigest():
        raise ValueError("use original ARC revision for this attempt")
    cluster = Cluster(lab.db.execute("SELECT config FROM gpu_profile").fetchone()[0])
    cluster.preflight()
    expected = template(name, row[0])
    obj = json.loads(cluster.call("get", "job", name, "-o", "json"))
    if obj["metadata"].get("labels", {}).get("arc-attempt") != name:
        raise ValueError("job ownership mismatch")
    if cancel:
        cluster.call(
            "delete", "job", name, "--cascade=foreground", "--wait=true", "--timeout=8s"
        )
        state, evidence = "cancelled", None
    elif any(
        c["type"] == "Failed" and c["status"] == "True"
        for c in obj.get("status", {}).get("conditions", [])
    ):
        state, evidence = "failed", None
    elif obj.get("status", {}).get("succeeded"):
        result = cluster.result(
            name, expected["spec"]["template"]["spec"]["containers"][0]["image"]
        )
        state, evidence = "completed", lab.blob(json.dumps(result).encode())
    else:
        return {"attempt": name, "state": "submitted"}
    with lab.tx():
        lab.db.execute(
            "UPDATE gpu_attempts SET state=?,evidence=? WHERE name=?",
            (state, evidence, name),
        )
    return {"attempt": name, "state": state, "evidence": evidence}
