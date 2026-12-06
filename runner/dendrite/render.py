"""Render the dedicated EXP-09 namespace and its scoped admission policy."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from arc_lab import dendrite_k8s
from arc_lab.executor import validate_image


def resource(api, kind, name, namespace=None, **body):
    metadata = {"name": name}
    if namespace:
        metadata["namespace"] = namespace
    return {"apiVersion": api, "kind": kind, "metadata": metadata, **body}


def render(image):
    validate_image(image)
    ns = dendrite_k8s.NAMESPACE
    rbac = "rbac.authorization.k8s.io/v1"
    admission = "admissionregistration.k8s.io/v1"
    dispatch = "arc-dispatch"
    namespace = resource("v1", "Namespace", ns)
    namespace["metadata"]["labels"] = {
        "pod-security.kubernetes.io/enforce": "restricted",
    }
    validations = [
        ("request.userInfo.username == " + json.dumps(f"system:serviceaccount:{ns}:{dispatch}"),
         "Only the dedicated ARC dispatcher may create experiment Jobs."),
        ("object.spec.activeDeadlineSeconds >= 120 && object.spec.activeDeadlineSeconds <= 86400"
         " && object.spec.backoffLimit == 0 && object.spec.ttlSecondsAfterFinished == 86400"
         " && object.spec.parallelism == 1 && object.spec.completions == 1"
         " && (!has(object.spec.suspend) || !object.spec.suspend)",
         "Use one bounded evaluation pod."),
    ]
    validations += [
        (
            "variables.pod.serviceAccountName == 'arc-experiment' && variables.pod.automountServiceAccountToken == false"
            " && variables.pod.restartPolicy == 'Never'"
            " && variables.pod.runtimeClassName in ['nvidia', 'crun']"
            " && variables.pod.enableServiceLinks == false && variables.pod.containers.size() == 1"
            " && (!has(variables.pod.initContainers) || variables.pod.initContainers.size() == 0)"
            " && (!has(variables.pod.ephemeralContainers) || variables.pod.ephemeralContainers.size() == 0)"
            " && variables.pod.volumes.size() == 1 && variables.pod.volumes[0].name == 'scratch'"
            " && has(variables.pod.volumes[0].emptyDir)",
            "Use the tokenless, single-container GPU runtime with scratch storage only.",
        ),
        (
            "variables.container.image == " + json.dumps(image)
            + " && variables.container.command == " + json.dumps(
                ["python3", "-I", "-B", "-c", dendrite_k8s.POD.read_text()]
            )
            + " && (!has(variables.container.args) || variables.container.args.size() == 0)"
            " && (!has(variables.container.envFrom) || variables.container.envFrom.size() == 0)"
            " && ((variables.pod.runtimeClassName == 'nvidia') == ('nvidia.com/gpu' in variables.container.resources.limits))"
            " && variables.container.securityContext.readOnlyRootFilesystem == true"
            " && variables.container.volumeMounts.size() == 1 && variables.container.volumeMounts[0].name == 'scratch'"
            " && variables.container.volumeMounts[0].mountPath == '/tmp'"
            " && !has(variables.container.volumeMounts[0].subPath) && !has(variables.container.volumeMounts[0].subPathExpr)",
            "Use the reviewed image, evaluator entry point and scratch mount.",
        ),
        (
            "variables.container.env.size() >= 4 && variables.container.env.size() <= 6"
            " && variables.container.env.all(e, has(e.value) && !has(e.valueFrom) && size(e.value) <= 120000"
            " && e.name in ['HOME', 'ARC_EXP09_CONFIGS', 'ARC_EXP09_WORKER',"
            " 'ARC_EXP09_BASELINE', 'ARC_EXP09_CANDIDATE', 'NVIDIA_VISIBLE_DEVICES'])"
            " && ((variables.pod.runtimeClassName == 'crun') =="
            " variables.container.env.exists(e, e.name == 'NVIDIA_VISIBLE_DEVICES' && e.value == 'void'))"
            " && variables.container.env.exists(e, e.name == 'HOME' && e.value == '/tmp')"
            " && variables.container.env.exists(e, e.name == 'ARC_EXP09_CONFIGS')"
            " && variables.container.env.exists(e, e.name == 'ARC_EXP09_WORKER' && e.value == "
            + json.dumps(dendrite_k8s.encode(dendrite_k8s.dendrite.WORKER.read_bytes()))
            + ") && variables.container.env.exists(e, e.name == 'ARC_EXP09_BASELINE')",
            "Use inline experiment inputs and the exact reviewed probe worker.",
        ),
    ]
    resources = [
        namespace,
        resource("v1", "ServiceAccount", dispatch, ns, automountServiceAccountToken=False),
        resource("v1", "ServiceAccount", "arc-experiment", ns, automountServiceAccountToken=False),
        resource("v1", "ResourceQuota", "arc-limit", ns, spec={"hard": {
            "count/jobs.batch": "10", "pods": "1", "requests.cpu": "1", "limits.cpu": "1",
            "requests.memory": "2Gi", "limits.memory": "2Gi",
            "requests.nvidia.com/gpu": "1", "limits.nvidia.com/gpu": "1",
        }}),
        resource("networking.k8s.io/v1", "NetworkPolicy", "arc-deny-all", ns,
                 spec={"podSelector": {}, "policyTypes": ["Ingress", "Egress"]}),
        resource(rbac, "Role", dispatch, ns, rules=[
            {"apiGroups": ["batch"], "resources": ["jobs"], "verbs": ["get", "create", "delete"]},
            {"apiGroups": [""], "resources": ["pods"], "verbs": ["get", "list"]},
            {"apiGroups": [""], "resources": ["pods/log"], "verbs": ["get"]},
            {"apiGroups": [""], "resources": ["resourcequotas"], "verbs": ["get"]},
            {"apiGroups": ["networking.k8s.io"], "resources": ["networkpolicies"], "verbs": ["list"]},
        ]),
        resource(rbac, "RoleBinding", dispatch, ns,
                 roleRef={"apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": dispatch},
                 subjects=[{"kind": "ServiceAccount", "name": dispatch, "namespace": ns}]),
        resource(admission, "ValidatingAdmissionPolicy", ns, spec={
            "failurePolicy": "Fail",
            "matchConstraints": {"resourceRules": [{
                "apiGroups": ["batch"], "apiVersions": ["v1"],
                "operations": ["CREATE"], "resources": ["jobs"],
            }]},
            "variables": [
                {"name": "pod", "expression": "object.spec.template.spec"},
                {"name": "container", "expression": "variables.pod.containers[0]"},
            ],
            "validations": [
                {"expression": expr,
                 "message": message}
                for expr, message in validations
            ],
        }),
        resource(admission, "ValidatingAdmissionPolicyBinding", ns, spec={
            "policyName": ns, "validationActions": ["Deny"],
            "matchResources": {"namespaceSelector": {
                "matchLabels": {"kubernetes.io/metadata.name": ns}
            }},
        }),
    ]
    return {"apiVersion": "v1", "kind": "List", "items": resources}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", required=True)
    print(json.dumps(render(parser.parse_args().image), indent=2))
