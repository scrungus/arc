# Protected inference and a persistent CPU executor

This offline rehearsal starts the reviewed Codex 0.173.0 image with a new empty profile, using private app-server stdio. Its only network peer is a scripted Responses fixture bound to loopback inside an isolated Podman network namespace. A separate tokenless Python container has no network and one disposable checkout. It owns the file and its check subprocess from admission through collection.

The controller registers two no-argument dynamic tools in `thread/start`. A call to `item/tool/call` must match the thread, turn, unique call ID, allowed tool and argument shape. The worker admits only the immutable synthetic snapshot, operation and path, accepts edit then check once each, and expires after 45 seconds. Its per-operation random capability travels only over private stdin. The model sees bounded success fields. No worker logs, shell, Kubernetes API or app-server account methods are forwarded. Closing the transport ends access. This fixture edits one fixed literal; it is not a general code editor.

On the prepared rootless runtime, run:

```sh
python runner/split-fixture/rehearse.py "$private_evidence_directory" "$fresh_operation_uuid"
```

An existing operation directory refuses replay before starting any container. A terminal mock usage update must agree with the scripted issuer before the controller stores the provider receipt. An unknown/partial operation retains its intent without automatic re-dispatch. The separate worker evidence records source digest, elapsed worktree lifetime, self plus waited-child user/system CPU, and the larger of self/child maximum RSS (KiB). An independent reference in the controller checks the returned bytes. The worktree lifetime includes waiting on inference; CPU/RSS exclude the app-server, provider and controller. A passed verdict is written only after worker exit and grade. These are isolated rehearsal receipts, outside all campaign ledgers.

`render.py UUID` renders the corresponding **review-only** tokenless Job for namespace `arc` with the fixed worker command, stdin once, no TTY, a pinned image, bounded emptyDir, 500m CPU and 384 MiB memory. No cluster submission or fallback exists in this rehearsal. Read-only Job/Pod/log access cannot feed a second action to a running process. The smallest proposed live transport is **one authenticated stdin/stdout attach to the fixed worker container**, initiated by the dedicated dispatcher and fenced to the admitted Job UID and owned Pod UID before and after attach. Kubernetes must authorize the actual attach upgrade; the POST subresource requires `create` on `pods/attach`. Review exact-name scoping and demonstrate an unrelated-Pod denial with the selected client before adding permission. Avoid granting exec or unrestricted namespace-wide attach. If exact scoping is infeasible, leave this route closed and review a dedicated authenticated job transport separately. Never send the provider profile or app-server bearer to the pod. This branch does not grant attach, start a live turn, enable normal campaigns or change the existing executor selector.

### Attach boundary verified offline

The installed v1.31.4+k3s1 client contacted only a disposable loopback endpoint, using an empty-user fixture kubeconfig. Running `python runner/split-fixture/probe_attach.py` captured its non-TTY upgrade metadata and deliberately refused the upgrade before any stream opened. For a named pod and worker container, the default attempted WebSocket GET and, after refusal, SPDY POST. Disabling remote-command WebSockets produced POST only. Both requested `/api/v1/namespaces/arc/pods/<exact-name>/attach` with container=worker and stdin, stdout and stderr enabled. Neither sent a Pod UID. The CLI also reads the named Pod to resolve the target.

For a single namespace RoleBinding, the v1.31.4 RBAC resource-rule matcher accepts a core `pods/attach`, `create`, exact-resourceName rule for that named POST. It does not match another name, `pods/exec` (including a shell), or the GET transport. Other grants remain additive. This was checked against the upstream resource-rule functions with synthetic attributes, not by creating Roles or performing a live upgrade. The matcher has no fields for UID, container, TTY, stream flags, or stdin bytes. A same-name replacement therefore matches. Pre/post UID checks detect some replacements but cannot atomically bind a name-addressed upgrade or retract bytes already delivered. Attach connects to an existing process; only its fixed protocol can reject invalid input. [Pinned RBAC implementation](https://github.com/kubernetes/kubernetes/blob/v1.31.4/plugin/pkg/auth/authorizer/rbac/rbac.go) · [Kubernetes RBAC resource names](https://kubernetes.io/docs/reference/access-authn-authz/rbac/#referring-to-resources)

**Rollout decision:** keep attach disabled for the permanent dispatcher. An independent operator could issue a one-use exact-name RoleBinding after observing the generated Pod, then remove the binding and terminate the session at the deadline. This needs a separate trusted issuer; RBAC has no intrinsic TTL, removing the binding alone does not close an upgraded stream, and name-based authorization still lacks peer identity. Do not grant the dispatcher permission to mint Roles or bind itself.

For a persistent worker, prefer reviewing a closed action channel with an independently attested worker identity bound to the admitted Pod UID and operation. An operator-owned issuer must verify that identity before the controller sends source or a capability. Limit both peers to one operation, fixed edit/check messages, sequence numbers, an absolute deadline and terminal closure. The existing private-stdio fixture does not establish remote peer attestation; its initial capability assumes the transport is already private. This option requires a separately reviewed bootstrap, route and revocation/lifetime test. Until then the already supported immutable Job per action is available for discrete work, with a separate resource receipt per Job.

### Rehearse discrete Jobs

With both fixture images already present in rootless Podman, create a private evidence directory and run:

```sh
mkdir -m 700 discrete-evidence
python3 runner/split-fixture/rehearse.py discrete-evidence "$(cat /proc/sys/kernel/random/uuid)" --discrete
```

One protected app-server turn requests three actions through private stdio. The Jobs API double runs each manifest's pinned Python command in a fresh, networkless container. Each request carries the registered base revision, one allowlisted file replacement, and the expected prior digest. The check returns a syntax diagnostic to the scripted Responses peer. The repair receives the same broken candidate checked in the previous Job. A separate container tests the complete submitted fixture. Existing operation intents refuse relaunch, including interrupted attempts; this rehearsal does not automatically recover an interrupted operation.

The synthetic envelope is capped at 2,048 input bytes and 4,096 terminal bytes. Job arguments and terminal logs are visible to authorized namespace readers. This transport is suitable only for the public synthetic fixture pending separate review of private artifact handling. Build caches and other temporary files end with each Job. Startup timings describe the local Podman simulation. Kubernetes scheduling latency, admission of this exact command, and cluster metric sampling require a separate cluster rehearsal.
