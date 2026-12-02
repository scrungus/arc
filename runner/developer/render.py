"""Render the fixed operator-run acceptance Job to stdout."""

import json
from pathlib import Path

if __package__:
    from .controller import CONTAINER, SECURITY
else:
    from controller import CONTAINER, SECURITY


def job():
    volume = {
        "name": "api",
        "projected": {
            "sources": [
                {"serviceAccountToken": {"expirationSeconds": 600, "path": "token"}},
                {
                    "configMap": {
                        "name": "kube-root-ca.crt",
                        "items": [{"key": "ca.crt", "path": "ca.crt"}],
                    }
                },
            ]
        },
    }
    code = Path(__file__).with_name("controller.py").read_text()
    container = {
        **CONTAINER,
        "command": ["python", "-I", "-c", code],
        "volumeMounts": [
            {"name": "api", "mountPath": "/run/arc-api", "readOnly": True}
        ],
    }
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"generateName": "arc-handoff-", "namespace": "arc-controller"},
        "spec": {
            "backoffLimit": 0,
            "activeDeadlineSeconds": 150,
            "ttlSecondsAfterFinished": 300,
            "template": {
                "spec": {
                    "restartPolicy": "Never",
                    "automountServiceAccountToken": False,
                    "serviceAccountName": "arc-controller",
                    "securityContext": SECURITY,
                    "containers": [container],
                    "volumes": [volume],
                }
            },
        },
    }


if __name__ == "__main__":
    print(json.dumps(job()))
