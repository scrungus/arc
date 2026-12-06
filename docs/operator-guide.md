# ARC operator guide

Run shell commands from the repository root unless a step tells you to change directories.

ARC runs bounded synthetic CPU experiments from a reviewed research contract and produces evidence you can replay. The working release has a deterministic planner, a separate evaluator process, a durable scheduler, a browser dashboard, and a loopback mock job gateway. A campaign brief is data. It cannot install an adapter or grant itself access.

## Start on Linux

Use a Git checkout, Git, Python 3.11+, and libseccomp.so.2. On an Apple-silicon Mac use the Linux VM for evaluation. The checkout must remain at the campaign's recorded revision while executing. No package install is needed for the CLI or dashboard. The optional MCP adapter needs the SDK in requirements-mcp.txt.

```sh
git clone https://github.com/scrungus/arc.git
cd arc
export ARC_HOME="$PWD/.arc"
./arc doctor
./arc init
c=$(./arc import examples/lookup.md)
./arc configure "$c" --task lookup --trials 2
digest=$(./arc validate "$c")
# Review the manifest printed by configure before approving its digest.
./arc approve "$c" "$digest"
./arc check "$c" index
./arc run "$c"
./arc report "$c" --markdown
./arc export "$c" --output lookup-evidence.zip
```

Extract the ZIP to a new local directory and run `python3 -I replay.py` there. Replay checks hashes and recomputes development and confirmation results. It compares exact answers and inspection counts; elapsed time varies. Only replay trusted bundles, since replay executes the included evaluator. For a separate domain try `examples/signal.md` with `--task signal`. The count fixture checks duplicate frequencies.

## Operate a campaign

- `import` preserves the brief verbatim and by hash. Recognized Markdown headings become research sections; unstructured prose remains available in the original. Import starts with zero trials, zero Codex sessions and no target permission. The compiler does not infer a custom experiment from arbitrary prose.
- `configure` proposes a versioned fixture, target and trial ceiling. Revised settings invalidate approval. After dispatch, create a new campaign to change the contract. By default each fixture tests the index and constant-output candidates. Repeat `--candidate` on configure to approve an ordered subset, for example `--candidate index --candidate memoize` to compare eager indexing with caching answers as queries arrive. Both must pass independent correctness and work gates. Among passing candidates the incumbent has the lowest total development inspections; ties retain the earlier incumbent.
- `check` quotes a trial without reserving it. `submit` atomically reserves one trial and one target slot. `tick JOB` executes that job; `result JOB` shows its state and artifact reference. Repeated submit returns the same job ID. Failed and cancelled attempts remain charged. No automatic retry or external spend.
- `run --once` advances one trial. For unattended execution, run `./arc scheduler` on the controller host and issue `./arc start CAMPAIGN` separately. Browser and initiating terminal may disconnect if the scheduler process remains running. Use your normal process supervisor; sleeping or powering down the controller stops progress.
- `./arc dashboard` opens a listener at **http://127.0.0.1:8765/**. It refreshes reports and exposes the same pause/resume/stop state transitions as the CLI. Loopback is for a trusted single-user machine. Do not proxy it publicly.
- `pause` stops new dispatch and lets an active evaluation drain. `steer --file NOTE` journals an instruction and pauses; `prioritize CAMPAIGN constant` changes the next candidate. Resume makes the campaign ready. Run it directly or use start to return it to the scheduler. `stop` cancels queued work and drains active work. `cancel JOB` is for queued jobs.
- If a process disappears after dispatch, the 45-second lease expires. Recovery marks the attempt ambiguous and holds the target slot. The status and evidence survive. Inspect the backend before recovery; there is deliberately no automatic redispatch or speculative confirmation of success.

## Evaluation and storage

SQLite WAL owns campaign versions, approvals, reservations, decisions and a monotonic event journal. Briefs, evaluator source and measurements are checksum-indexed blobs. Each campaign also has a private bare Git repository under `ARC_HOME/workspaces` with reproducible candidate-plan commits, including rejected candidates. The incumbent points to an accepted job and its source snapshot.

A candidate is a registered method name, never a command or executable patch. The harness measures the scan control and treatment on three predeclared seeds, counts preprocessing, checks all answers and requires a work reduction on each repetition. A passing development result must also pass three supervisor-selected confirmation seeds. The operator export includes those results for replay. Agent-facing mock results omit confirmation data. Current built-ins have one optimization objective; wall time is diagnostic. Rejected and failed trials are retained. These are synthetic tests of the harness, not Jev performance measurements.

The trusted evaluator launches with an empty environment, a private working directory, a two-second CPU limit and a 128 MiB address-space limit. Before computing answers, Linux seccomp restricts it to memory management, timing and existing file descriptors. Socket creation, file open, fork and exec are denied. Failure to install the filter fails the trial. This boundary applies to the pure computation phase. The controller, Python startup and fixture implementation are trusted. The same-account dashboard, checkout and database are operator-only. This is **not a sandbox for arbitrary submitted Python**, a multi-tenant isolation guarantee or a tamper-proof grader against an operator.

For optional outer container isolation, configure `--image repository@sha256:DIGEST` before approval. The image must already exist locally and contain Python 3 and libseccomp. The controller invokes Docker with no mounts, network disabled, a read-only root, nonroot UID, dropped capabilities, no new privileges, a PID cap, one CPU and 192 MiB. Image pulling is disabled. No host socket, credential directory or Kubernetes config is mounted. This path fails closed if the image or runtime is unavailable. Request/deny behavior was tested; a successful image-backed launch was not validated in the build environment.

## Mock job gateway and MCP

Configure a campaign with `--target mock`, then approve it. The gateway runs on the controller host and simulates a remote worker using the same trusted evaluator. It is a contract test and does not contact lab hardware.

```sh
export ARC_MOCK_TOKEN="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
python3 -m arc_lab.gateway "$c"
```

The token is scoped to the one campaign bound at startup. Keep it outside files, manifests and command-line arguments. The loopback HTTP API accepts authenticated JSON POSTs at `/v1/check`, `submit`, `status`, `cancel`, `result` and `usage`. Inputs are respectively a method, a method, a job ID, a job ID, a job ID and an empty object. For example, the method object is `{"method":"index"}`. The gateway dispatches accepted jobs asynchronously. Request bodies and Authorization headers are not logged. Authenticated submission after a lost reply returns the original job. For the optional stdio MCP facade, install `requirements-mcp.txt` in a local venv and run `python -m arc_lab.mcp_server` with the same token. Tool schemas and validation share the operation definitions and the checked-in capability declaration.

## Codex, Jev and the homelab

Run `./arc planner-preflight` to probe the installed standalone CLI with bubblewrap.
The offline namespace exposes the CLI binary and a dedicated private ARC profile.
The planner transport and response parser have subprocess tests with a CLI double.
Subscription inference and device login are disabled pending a verified isolated
transport with provider-only connectivity and no model tools.

To stage a supplied Jev brief, run `./arc import /path/to/02-jev-semantic-database-research-prompt.md`. Review the draft. The bundled fixtures can exercise the framework but do not implement Jev. Before commissioning Jev, register its actual baseline, implement its evaluator and define synthetic or licensed data, gates and approved resource limits. No Jev brief was included in this checkout.

Run the controller outside Kubernetes. The mock remote gateway remains available.
The separate GPU adapter below is limited to one fixed synthetic CUDA diagnostic.
JupyterHub can be used independently for manual analysis.

## Verification

```sh
python3 -m unittest discover -s tests -v
```

The core suite uses only the standard library. With the optional MCP SDK installed it also exercises the actual MCP stdio handshake and a tool call through the HTTP gateway. See [development notes](../DEVELOPMENT.md) for scope and remaining work.

### Three-input CPU jobs

From the ARC checkout, the operator runs `./arc setup cpu --jobs 5` once.
Setup runs the confined evaluator, pins its digest and approves five submissions
in this ARC home. Repeating setup preserves the consumed allowance. A researcher runs:

    ./arc job "Compare repeated count queries" cpu count@1

The prompt is retained as the research question. The evaluator selects the actual
synthetic workload. Available versions are count@1, lookup@1 and signal@1.
Every submission runs all three registered candidates and their paired baseline.
The existing dashboard, report and export commands use the resulting campaign ID.
A crash during launch can consume one admission. The operator can inspect the
campaign timeline before resubmitting. The GPU module is a staging adapter for a
fixed CUDA diagnostic and requires independent cluster validation before use.

### Iterating on a CPU evaluator

Use a Git worktree for an evaluator proposal. For example, commit the following
JSON as `count-v2.json` in your experiment worktree.

    {"version":"count@2","parent":"count@1","seeds":[11,29,53]}

The operator reviews the file and approves its exact SHA-256 with
`./arc approve-evaluator count-v2.json REVIEWED_DIGEST`. Selecting `count@2`
reruns the baseline and every registered candidate, including the prior incumbent.
Compare scores within that run. The proposal can change public development seeds
only. The correctness gate, private confirmation seeds and permissions are
controller-owned. Operator commands require trusted local access. ARC does not
grant experiment authors a shell on the controller.

### Optional k3s diagnostic

The cluster operator first provisions the dedicated namespace, restricted pod
security, GPU quota, deny-all network policy and scoped service accounts from the
companion homelab chart. Verify CNI policy enforcement and obtain a dedicated
arc-dispatch kubeconfig and a vetted digest-pinned image with Python and CUDA
PyTorch. Keep that kubeconfig outside the checkout. Then run:

    ./arc setup gpu --jobs 1 --kubeconfig /operator/arc-dispatch.yaml --image REGISTRY/IMAGE@sha256:DIGEST
    ./arc job "Validate integer reduction on CUDA" gpu cuda-squares@1
    ./arc gpu-status ATTEMPT
    ./arc gpu-cancel ATTEMPT

Setup checks identity, quota, network policy and server admission by dry-run.
Submission runs fixed code with a 90-second deadline. Status independently checks
the exact integer result and records evidence. Query within 24 hours, before the
Job TTL expires. Unknown submission outcomes keep their reservation for review.
The GPU request reserves one schedulable slot. On time-sliced hardware it does
not guarantee exclusive VRAM or uncontended timing. Research network acquisition
and arbitrary workloads are unavailable on this adapter.

For the pinned Linux amd64 CLI, run `./arc planner-preflight --provider` from
the release checkout on the rootless Podman host. It builds disposable images,
checks the unsigned-in CLI, verifies provider TLS and proxy denials, and tests
whether a sandboxed process can read a synthetic marker inside CODEX_HOME.
After it succeeds, use `./runner/preflight device-login` in a private terminal.
Keep that process running during authorization. For a reconnectable private
TTY use `tmux new-session -s arc-device './runner/preflight device-login'`
on the trusted operator host if tmux is installed. Device output stays in
that terminal. The only persistent login storage is the labelled Podman volume
`arc-codex-device-v1`. After sign-in, `./runner/preflight smoke` checks
subscription status and submits one fixed literal prompt with a 60-second
deadline. Campaign workers cannot invoke this operator command.

### Offline local GPU

On the provisioned Linux amd64 Podman host, submit the fixed CUDA memory diagnostic:

    ./arc job "Verify CUDA device-memory readback" local-gpu cuda-words@1

Operator setup is `./arc setup local-gpu --jobs 2`. It needs rootless Podman,
PyYAML, a C compiler, NVIDIA's standard device-0 CDI declaration and access to
the pinned Debian base image. Setup builds and pins the worker by image ID and
checks its isolation before recording the allowance. Each submission consumes
one admission, including failed attempts. The prompt is retained in SQLite and
never reaches the container. The controller compares all 64 returned words to
the expected values and saves the raw readback and result in the evidence store.

The compute-only container has no external network, a read-only root, no
capabilities, a 20-second runtime limit, 192 MiB of RAM, 0.25 CPU, and a 4 KiB
result limit. The fixed Podman slot and account-wide lock serialize ARC access
to device 0. Other services may still use the GPU. An interrupted attempt
stays blocked for operator inspection. This version measures CUDA memory
correctness. Jev evaluation and the k3s dispatcher are separate environments.

### Developer identity acceptance check

With the homelab ARC controller chart synced, an operator can start one bounded
check using `python3 runner/developer/render.py | kubectl create -f -`.
Read its outcome with `kubectl -n arc-controller logs job/<returned-name>`.
The controller has no listener and requests a projected ten-minute API credential.
Only its container mounts the projection. It tests its authenticated identity,
creates, updates and removes one fixed tokenless Pod in arc-dev, and verifies
the Secret and cross-namespace denials. The Job expires after completion.

### Fixed Kubernetes developer CPU job

On a trusted lab controller checkout, the operator runs `./arc setup dev-cpu --jobs 1`.
This authorizes one submission for roughly five minutes. The setup process creates
a deadline-limited controller Job and opens a private stdin attachment. Its
local helper needs the operator's configured kubectl context until cleanup.
The helper accepts only a fixed start or cancel signal. The three-input client
needs access to the same trusted ARC home and no Kubernetes credentials.

```sh
./arc job "Check the synthetic integer reduction" dev-cpu integer-squares@1
./arc dev-status
```

The tokenless CPU Job sums the squares of integers 0 through 255. ARC checks
the observed integer against the independent closed-form result and stores
the measurement, evaluator version, authority digest and brief in its evidence
store. Retry the identical command or use status after a client disconnect.
Use `./arc dev-cancel` to request cancellation. Failed or ambiguous attempts
consume the slot; the controller and child have deadlines and TTL cleanup.
The local helper and its files belong to the trusted operator account. Keep
agent-authored code outside that account. Separate setup is required for
another slot. This workflow exercises a fixed evaluator for synthetic data.

### Continuing after one interrupted planner receipt

An interrupted planner normally blocks the next inference admission. If its process has terminated and the receipt cannot be recovered, the campaign operator can acknowledge that one unknown. First inspect the interrupted journal and its completed predecessor from the installed controller checkout.

```sh
python3 -m campaigns.jev.waive_receipt "$base" "$interrupted/loop.db" "$previous/loop.db"
```

Confirm the old launcher and provider process have exited. Supply the exact campaign and operation IDs from inspection, a reason, and a positive additional measured-token allowance.

```sh
python3 -m campaigns.jev.waive_receipt "$base" "$interrupted/loop.db" "$previous/loop.db" \
  --campaign "$campaign" --operation "$operation" --confirm-terminated \
  --reason "$reason" --additional-measured-tokens "$allowance"
```

This takes the commission writer lock, verifies the journal hashes and predecessor registration, and records the exception once. Continue in a fresh tranche from the completed predecessor. The interrupted journal stays incomplete. A different unknown receipt blocks again. The original campaign and role limits still apply. The additional limit caps admissions against measured usage at acknowledgment plus the allowance. A call can cross that threshold before usage arrives. While any receipt remains unknown, exact total usage and guaranteed remaining headroom are unknown. A late verified receipt counts once, including against the measured ceiling. Historical waivers stay visible.

### Resuming a catalog worker after the planner ceiling

When a serial metered planner selects an enabled catalog worker on its last allowed call, ARC checkpoints the selection before starting the worker. The report includes the task ID, exact task manifest, catalog digest, prediction and decision digest. Resume the same commission or launch a fresh compact continuation from its completed checkpoint with the same worker approval. ARC dispatches the worker first, runs its registered evaluator and produces a checkpoint without another planner call. Use that checkpoint for subsequent planning.

If approval, budget or receipt checks fail, the worker stays queued. A crash after the exclusive dispatch claim requires reconciliation. ARC never retries an ambiguous worker. A recorded outcome is reusable from either continuation without another charge or evaluation. A product build request recorded through `specify_build` is research evidence. The compact handoff surfaces the requested behavior and missing executable binding for the next planner.

### Recovering a stopped serial worker with no candidate

When the provider reports final usage but its final answer fails the structured-output contract, ARC retains the receipt and output digest, records a terminal failure and passes the failure to the next planner. There is no candidate to promote.

For a legacy interrupted serial catalog task, inspect the exact task, operation and journal checksum under the campaign and tranche locks. Run the same command with `--apply` only after the inspection succeeds.

```sh
python3 -m campaigns.jev.recover_unusable "$base" "$tranche" \
  --task "$task" --worker "$worker" --journal-sha256 "$journal_sha"
```

Recovery requires a terminated runner, a verified planner selection, linked settled role receipts, an unsuccessful worker journal that ended before candidate evaluation, and a workspace containing only that journal. A generic legacy failure establishes that the invocation returned no candidate. Its exact parser error and output digest may be unavailable. Recovery preserves all charges and creates a failed checkpoint that can be used as a compact predecessor.

For a registered single-file source replacement, the Codex worker receives the pinned source and returns up to eight disjoint edits. Each edit identifies a unique literal anchor in the original file. The CLI receives a fixed JSON Schema, and ARC checks the path, anchors, 16 KiB response limit and 32 KiB final source limit before reconstructing the original evaluator input. The evaluator still decides acceptance. Rejected envelopes retain final usage when available and record a short diagnostic in the private worker journal. These byte limits constrain the accepted artifact; provider reasoning and token consumption are metered separately.

For a metered serial continuation, `--continuation-trials N` selects 1–12 registered trials (default 1). A build request consumes one trial and its rationale remains evidence for the next selection. The planner-call ceiling is independent. A worker can run only after a fresh selection of an approved catalog task and normal budget admission. The report records `trial_limit`, `trials_used` (including a rejected worker), and `experiments` with recorded results. Continue from the latest completed report; a fresh directory cannot spend the same serial predecessor again.

Both installed compact launchers accept `CAMPAIGN PREDECESSOR_LOOP_DB FRESH_TRANCHE [TRIALS PLANNER_CALLS]`. Omit both numbers for one trial and two planner calls, or append `3 5` for up to three trials and five planner calls. Both positional limits must be integers from 1 through 12.

For a serial commission, select `--worker-backend codex-snapshot` to let a
registered single-file replacement task edit its pinned `src/main.rs` with
the CLI patch tool. Other registered task formats retain their existing text
contract. The mastermind configuration is independent.

The controller compares the collected source with the pinned base, then runs
the task's independent evaluator. The snapshot is limited to 1 MiB and 128
inodes. The collector accepts one regular UTF-8 source file up to 32 KiB.
A provider receipt checkpoint precedes collection. An interrupted collection
with a complete receipt can fail the task with attributable usage. An
interruption before that checkpoint leaves the reservation unresolved.
An operation directory under `~/.local/state/arc-snapshot-v1/` records the
private base, receipt and any collected artifact. Preserve it for diagnosis.

A serial metered continuation using the snapshot backend and the same approved
catalog can offer a one-time repair of its immediately preceding independently
rejected single-file candidate. The mastermind sees the repair alongside the
existing choices. Selecting it starts a fresh worker from the retained,
receipt-verified source. The controller reconstructs the prior patch, records
both base digests, and grades the full resulting source with the original
evaluator. Compiler codes, when available, are hints extracted from the
independent gate's output. Console text is excluded. A repair rejection does
not create another repair option.

Each admitted model call can include multiple provider requests. Token
accounting settles on the attributable CLI receipt. A campaign ceiling or
role allowance can deny another admission, but a call already in flight can
overshoot its remaining allowance, including in soft mode.

### DENDRITE EXP-09

The operator can replay EXP-09 on a Linux host with an existing Python runtime
that imports PyTorch and NumPy. The smoke profile checks the plumbing. The
baseline profile runs the synthetic EXP-09 task at full and zero coupling with
three paired seeds by default. The report includes connected, isolated, shuffled
message and monolith losses. Its evidence digest identifies the report in ARC's
blob store. The report links the raw probe rows, logs and evaluator source.

Run with a reviewed commit in a local DENDRITE checkout. This operator command
executes its Python code on the host. Use an isolated execution host for code
you have not reviewed. Keep Git credentials with the trusted Git operator.

```sh
./arc dendrite-exp09 --repo "$DENDRITE_REPO" --python "$DENDRITE_PYTHON" --baseline HEAD
./arc dendrite-exp09 --repo "$DENDRITE_REPO" --python "$DENDRITE_PYTHON" \
  --baseline HEAD --profile baseline --device cpu
./arc evidence REPORT_DIGEST > report.json
```

Use `--device cuda` on a host where the selected PyTorch runtime has CUDA access.
Retain the interpreter and dependency environment that produced the report. CPU
and CUDA reports record their runtime and should be compared separately.

To iterate, create `arc/dendrite-accepted` at the reviewed baseline. Have a
planner or worker create each candidate commit in a separate Git worktree
starting from that branch. The worker can read the research agenda, results
and source. Keep the accepted branch out of any worktree so promotion can
advance it atomically.

```sh
git -C "$DENDRITE_REPO" branch arc/dendrite-accepted BASELINE_SHA
git -C "$DENDRITE_REPO" worktree add -b arc/exp09-trial-1 "$TRIAL_WORKTREE" arc/dendrite-accepted
# The worker edits model or runtime code and commits in "$TRIAL_WORKTREE".
./arc dendrite-exp09 --repo "$DENDRITE_REPO" --python "$DENDRITE_PYTHON" \
  --baseline arc/dendrite-accepted --candidate arc/exp09-trial-1 --profile baseline
```

EXP-09 candidate comparisons hold the experiment and synthetic data generator
fixed. Review development measurements, choose the minimum practical gain
and null tolerance in NLL units from baseline variability, and confirm on
fresh seeds before promotion. The minimum gain applies to the connected loss
improvement, the change in communication gain, and the candidate's real
versus shuffled message gain. At zero coupling both the mean communication
gain and the mean message gain must be within the null tolerance.

```sh
./arc dendrite-promote --repo "$DENDRITE_REPO" --branch arc/dendrite-accepted \
  --development-evidence DEVELOPMENT_DIGEST --evidence CONFIRMATION_DIGEST \
  --min-gain "$MIN_GAIN" --null-tolerance "$NULL_TOLERANCE"
git -C "$DENDRITE_REPO" push origin arc/dendrite-accepted
```

Promotion checks the branch still points at the scored baseline. The next
trial starts from the updated ref. The push uses the operator's normal Git
credentials. An SSH origin uses SSH credentials. For an HTTPS origin, GitHub
CLI credentials can be configured with `gh auth setup-git`.

#### Kubernetes EXP-09

Kubernetes handles scheduling and runs training inside the evaluator Job. The
planner and source worker can exit once they have a commit and an attempt ID.
The controller can collect the result later from any session that uses the same
ARC home. The dedicated `arc-exp09` namespace has one evaluator pod slot and a
one-GPU quota. The diagnostic namespace remains separate.

The cluster operator renders the dedicated namespace, quota, scoped dispatcher
and admission policy with the vetted PyTorch image digest:

```sh
python3 runner/dendrite/render.py --image "$EXP09_IMAGE" > exp09-cluster.json
kubectl create -f exp09-cluster.json
```

Use a kubeconfig scoped to `system:serviceaccount:arc-exp09:arc-dispatch` on
the controller. The training pod uses a separate service account without a
mounted token or access to GitHub. The controller stages only the source
directories used by EXP-09. The synthetic experiment needs no dataset
download. Run development and confirmation as separate Jobs with disjoint
seeds.

```sh
./arc dendrite-k8s-submit --repo "$DENDRITE_REPO" --baseline arc/dendrite-accepted \
  --candidate arc/exp09-trial-1 --profile baseline --seeds 0 1 2 \
  --deadline 7200 --kubeconfig "$EXP09_KUBECONFIG" --image "$EXP09_IMAGE"
./arc dendrite-k8s-status ATTEMPT --kubeconfig "$EXP09_KUBECONFIG"
./arc evidence REPORT_DIGEST > report.json
```

Schedule collection before the Job's 24-hour TTL expires. ARC stores raw
measurements and the Kubernetes Job identity when collection succeeds.
A lost submission response leaves the attempt reserved until its Job is
reconciled, so the controller does not accidentally start a duplicate Job.
