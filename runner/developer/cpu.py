"""Runs inside the bounded controller. Only two literal stdin messages are valid."""

import select
import sys
import time


def cpu_session():
    # setup attaches stdin before the operator hands the slot to the local CLI.
    if (
        not select.select([sys.stdin], [], [], 300)[0]
        or sys.stdin.readline() != "run-v1\n"
    ):
        return
    identity = api(
        "POST",
        "/apis/authentication.k8s.io/v1/selfsubjectreviews",
        {"apiVersion": "authentication.k8s.io/v1", "kind": "SelfSubjectReview"},
        expected=201,
    )
    if (
        identity["status"]["userInfo"]["username"]
        != "system:serviceaccount:arc-controller:arc-controller"
    ):
        raise RuntimeError("unexpected identity")
    base = "/apis/batch/v1/namespaces/arc-dev/jobs"
    spec = {
        "restartPolicy": "Never",
        "serviceAccountName": "arc-workload",
        "automountServiceAccountToken": False,
        "activeDeadlineSeconds": 45,
        "securityContext": SECURITY,
        "containers": [
            {
                **CONTAINER,
                "command": [
                    "python",
                    "-I",
                    "-c",
                    "import os; assert not os.path.exists('/run/arc-api') and not os.path.lexists('/var/run/secrets/kubernetes.io/serviceaccount/token'); print(sum(x*x for x in range(256)))",
                ],
            }
        ],
    }
    child = api(
        "POST",
        base,
        {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {"generateName": "arc-cpu-"},
            "spec": {
                "ttlSecondsAfterFinished": 30,
                "activeDeadlineSeconds": 60,
                "backoffLimit": 0,
                "template": {"spec": spec},
            },
        },
        expected=201,
    )
    name = child["metadata"]["name"]
    uid = child["metadata"]["uid"]
    path = base + "/" + name
    try:
        for _ in range(65):
            if select.select([sys.stdin], [], [], 0)[0]:
                raise RuntimeError("cancelled or attachment closed")
            state = api("GET", path).get("status", {})
            if state.get("failed"):
                raise RuntimeError("child failed")
            if state.get("succeeded"):
                break
            time.sleep(1)
        else:
            raise RuntimeError("child deadline")
        pods = api(
            "GET",
            "/api/v1/namespaces/arc-dev/pods?labelSelector=batch.kubernetes.io%2Fcontroller-uid%3D"
            + uid,
        )["items"]
        if (
            len(pods) != 1
            or pods[0]["status"]["phase"] != "Succeeded"
            or not any(
                r["uid"] == uid and r.get("controller")
                for r in pods[0]["metadata"]["ownerReferences"]
            )
        ):
            raise RuntimeError("unverified child")
        # The terminated container's fallback log is not available on success;
        # read the exact owned Pod's fixed, bounded numeric stdout.
        value = api(
            "GET",
            "/api/v1/namespaces/arc-dev/pods/"
            + pods[0]["metadata"]["name"]
            + "/log?container=check&limitBytes=64",
        )
        if type(value) is not int:
            raise RuntimeError("invalid observation")
    finally:
        api(
            "DELETE",
            path,
            {
                "apiVersion": "v1",
                "kind": "DeleteOptions",
                "propagationPolicy": "Background",
                "preconditions": {"uid": uid},
            },
            expected=(200, 202),
        )
    print(json.dumps({"child": name, "uid": uid, "sum_squares": value}), flush=True)


cpu_session()
