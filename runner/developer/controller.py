"""Fixed, bounded in-cluster identity acceptance test. No request parameters."""

import http.client
import json
import ssl
import time
import uuid
from pathlib import Path

IMAGE = "pytorch/pytorch@sha256:417bd75df6365104c283ea4c1651fb3530d9eb5a4c2fafa51943cff2a94e6385"
SECURITY = {
    "runAsNonRoot": True,
    "runAsUser": 65532,
    "seccompProfile": {"type": "RuntimeDefault"},
}
LIMITS = {"cpu": "100m", "memory": "96Mi", "ephemeral-storage": "16Mi"}
CONTAINER = {
    "name": "check",
    "image": IMAGE,
    "resources": {"limits": LIMITS, "requests": LIMITS},
    "securityContext": {
        "allowPrivilegeEscalation": False,
        "readOnlyRootFilesystem": True,
        "capabilities": {"drop": ["ALL"]},
    },
}


def api(method, path, body=None, *, expected=200):
    directory = Path("/run/arc-api")
    connection = http.client.HTTPSConnection(
        "kubernetes.default.svc",
        timeout=5,
        context=ssl.create_default_context(cafile=str(directory / "ca.crt")),
    )
    try:
        headers = {
            "Authorization": "Bearer " + (directory / "token").read_text().strip(),
            "Content-Type": "application/merge-patch+json"
            if method == "PATCH"
            else "application/json",
        }
        connection.request(
            method, path, None if body is None else json.dumps(body), headers
        )
        response = connection.getresponse()
        if response.status not in (
            (expected,) if isinstance(expected, int) else expected
        ):
            raise RuntimeError(
                f"{method} {path} returned {response.status}, expected {expected}"
            )
        if response.status >= 400:
            return None
        return json.loads(response.read(131072))
    finally:
        connection.close()


def main():
    review = api(
        "POST",
        "/apis/authentication.k8s.io/v1/selfsubjectreviews",
        {"apiVersion": "authentication.k8s.io/v1", "kind": "SelfSubjectReview"},
        expected=201,
    )
    if (
        review["status"]["userInfo"]["username"]
        != "system:serviceaccount:arc-controller:arc-controller"
    ):
        raise RuntimeError("unexpected controller identity")
    name = "arc-handoff-" + uuid.uuid4().hex[:16]
    work = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": name},
        "spec": {
            "serviceAccountName": "arc-workload",
            "automountServiceAccountToken": False,
            "restartPolicy": "Never",
            "activeDeadlineSeconds": 45,
            "securityContext": SECURITY,
            "containers": [
                {
                    **CONTAINER,
                    "command": [
                        "python",
                        "-I",
                        "-c",
                        "import os,sys; sys.exit(int(os.path.lexists('/var/run/secrets/kubernetes.io/serviceaccount/token') or os.path.exists('/run/arc-api')))",
                    ],
                }
            ],
        },
    }
    api("POST", "/api/v1/namespaces/default/pods?dryRun=All", work, expected=403)
    api(
        "GET",
        "/api/v1/namespaces/arc-dev/secrets/arc-nonexistent-handoff-test",
        expected=403,
    )
    collection = "/api/v1/namespaces/arc-dev/pods"
    pod = api("POST", collection, work, expected=201)
    uid = pod["metadata"]["uid"]
    path = collection + "/" + name
    try:
        updated = api(
            "PATCH",
            path,
            {"metadata": {"uid": uid, "labels": {"arc-handoff": "verified"}}},
        )
        if updated["metadata"]["labels"].get("arc-handoff") != "verified":
            raise RuntimeError("workload update not observed")
        for _ in range(25):
            phase = api("GET", path)["status"]["phase"]
            if phase == "Succeeded":
                break
            if phase == "Failed":
                raise RuntimeError("workload failed")
            time.sleep(2)
        else:
            raise RuntimeError("workload deadline")
    finally:
        api(
            "DELETE",
            path,
            {
                "apiVersion": "v1",
                "kind": "DeleteOptions",
                "preconditions": {"uid": uid},
            },
            expected=(200, 202),
        )
        for _ in range(25):
            try:
                api("GET", path, expected=404)
                break
            except RuntimeError as error:
                if "returned 200," not in str(error):
                    raise
                time.sleep(1)
        else:
            raise RuntimeError("cleanup deadline")
    print(
        "verified projected controller identity, cross-namespace and Secret denials, tokenless workload success, create/update/delete and confirmed absence",
        name,
    )


if __name__ == "__main__":
    main()
