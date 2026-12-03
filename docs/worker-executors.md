# CPU worker executor review

The three-input CLI has a fixed synthetic CPU edit and an independent byte-for-byte evaluator. Run setup in a dedicated campaign home and select one executor. The selected executor, policy digest, allowance and consumption persist there.

```sh
./arc --home .arc-cpu-review setup scoped-edit-cpu --executor podman --jobs 1
./arc --home .arc-cpu-review job 'Exercise the registered edit' scoped-edit-cpu synthetic-edit@1
```

Use a separate home and specify `--executor k3s` for the cluster. Setup expects the trusted in-cluster controller with its short-lived projected credential and CA. Setup checks the identity and submits a server-side dry run. The Podman profile requires the same reviewed image to be already present, rootless Podman, and a network-disabled container. Neither executor accepts a command, repository, image or destination from the prompt.

## GitOps interface

The Job name is `arc-edit-<operation-uuid>` in namespace `arc`. The trusted submitter is `arc-controller:arc-k3s-dispatch`; the pod runs as `arc:arc-workload` with token automount disabled, no mounts and no GPU. The reviewed Python digest is pinned in `arc_lab/patch_executor.py` and matches homelab draft #9. The Job has one completion, one pod, zero retries, a 45-second deadline and a one-hour cleanup TTL. ARC collects the single JSON result from the terminal Job's owned pod, validates the exact file, records the terminal condition and optional final pod metrics sample, and requests foreground deletion with a UID precondition. A missing sample is recorded as null. An interrupted submit has a local operation marker; investigate by name/UID before any further admission. There is no automatic replay of an ambiguous submit.

The edit consists of one bounded registered source file and its exact anchors, supplied as a JSON data argument. Anyone with permission to read the Job or pod logs can see this material. Use public or synthetic source for this review. The worker never receives an evaluator, repository credential or provider profile. No configuration objects, pod exec or broad Kubernetes access are needed. The fixture test exercises the API contract over localhost and runs the rendered Python command. Live admission, network denial, resource enforcement and kubelet image availability require a separate cluster rehearsal.

## Accepted-source research path

The serial worker accepts an operator-owned JSON registry with shape
`{"version":1,"environments":{"<approved environment revision>":"podman"}}`.
Supply the registry path in `ARC_WORKER_EXECUTORS_FILE` and its SHA-256 in `ARC_WORKER_EXECUTORS_SHA256`. A configured registry must explicitly match the environment. The released no-registry Podman route remains the default. The async launcher rejects a configured registry pending async reconciliation coverage.

With a supported registered environment set to `k3s`, the inference adapter requests bounded structured edits separately. Only the base source and validated edits enter the CPU Job. The controller checks the result against the approved base and existing independent exact-tree evaluator. Jobs needing interactive Cargo feedback are refused before a worker provider reservation. This review does not support an interactive model editing a full Git checkout in a pod.

Before any real provider-backed cluster rollout, validate controller bootstrap and durable campaign storage, provide a scoped handoff between isolated inference and the in-cluster submitter, and rehearse it without credentials in workload pods. A future in-pod inference client would need separately validated provider-only egress and short-lived scoped authorization. The default-deny policy can remain in place for this CPU fixture. No live usage or budget is needed for the included tests.
