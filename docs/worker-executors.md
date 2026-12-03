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

## Interactive checkout handoff (offline review)

A rootless, credential-free rehearsal uses the checksum-pinned Codex CLI and code-mode host with a loopback mock issuer. It edits a synthetic tracked Rust checkout, asks the fixed Cargo tool for a diagnostic, corrects the edit, and passes the independently graded candidate to accepted Git. Run `bash tests/accepted-tip-podman.sh serial` in the prepared offline test environment. The framing test runs on the actual stopped workspace before reclamation and compares the transferred bytes with the existing collector's artifact.

For k3s, keep the worker as a regular init container. Start a fixed, read-only checker as a native sidecar before it. Only the worker can write the bounded checkout. The collector runs as the main container after the worker exits and mounts the checkout read-only. Give it the immutable base inventory separately. Keep all evaluator files, provider credentials and the dispatch identity out of these containers. For the fixture, an isolated mock issuer on the same pod loopback needs no external egress. No arbitrary commands or model-specified pod fields enter this contract.

The collector emits one bounded JSON frame for one approved file (32 KiB maximum). It compares the full stopped inventory with the seed, rejects links, other file changes and mode changes, and binds the artifact to the operation, base commit, environment digest and original file digest. Controller collection checks the dedicated dispatch identity, Job and Pod UID, worker and collector exit status and restart counts, and rereads Pod identity after the log request. It records the artifact only against an existing attributable settled worker receipt; an absent receipt remains unknown. Result replay is idempotent, a conflicting replay is refused, and a missing metrics sample stays null. Persist the candidate before requesting UID-preconditioned cleanup. The independent exact-tree grader remains the sole route to promotion.

**Deployment gate.** The only image currently approved for the CPU Job was checked offline and contains none of Codex, its code-mode host, Cargo, rustc, the checker or bubblewrap on PATH. The checkout worker is therefore unavailable for live selection. The first GitOps review needs immutable registry image digests for the CLI, fixed checker and trusted collector/seed (or a reviewed multipurpose image split across these container roles), plus support for the native sidecar layout. For a first synthetic rehearsal, bake a public synthetic base and offline dependencies into a digest-pinned seed image. The existing namespaced Job and pod/log verbs suffice for that rehearsal. No exec, attach, Secret, PVC or ConfigMap access is required. Size the combined sidecars within namespace quota, with an initial 180-second Job deadline, two 35-second checks, and bounded scratch. The previous rootless compiler allowance was 2 CPUs and 2 GiB; its successful test does not establish that the namespace's 1 CPU/512 MiB container limit suffices.

For real jobs, a separately approved data channel must bind each accepted Git snapshot and vendor inventory to its digest, and an operator-controlled inference relay must authenticate the admitted operation and report authoritative usage separately. The current projected Kubernetes identity stays in the trusted controller; it cannot act as a subscription credential. Rehearse missing identity, missing artifact, interrupted receipt, denied egress, cleanup and CPU/RAM limits with the mock before any live provider review. This branch does not enable either channel or change network policy.
