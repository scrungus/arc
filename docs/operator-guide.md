# ARC operator guide

Run shell commands from the repository root unless a step tells you to change directories.

ARC runs bounded synthetic CPU experiments from a reviewed research contract and produces evidence you can replay. The working release has a deterministic planner, a separate evaluator process, a durable scheduler, a browser dashboard, and a loopback mock job gateway. A campaign brief is data. It cannot install an adapter or grant itself access.

## Start on Linux

Use a Git checkout, Git, Python 3.11+, and libseccomp.so.2. On an Apple-silicon Mac use the Linux VM for evaluation. The checkout must remain at the campaign's recorded revision while executing. No package install is needed for the CLI or dashboard. The optional MCP adapter needs the SDK in requirements-mcp.txt.

```sh
git clone https://github.com/scrungus-homelab/arc.git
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

A candidate is a registered method name, never a command or executable patch. The harness measures the scan control and treatment on three predeclared seeds, counts preprocessing, checks all answers and requires a work reduction on each repetition. A passing development result must also pass three supervisor-selected confirmation seeds. The operator export includes those results for replay. Agent-facing mock results omit confirmation data. Current built-ins have one optimization objective; wall time is diagnostic. Rejected and failed trials are retained. These are synthetic tests of the harness, not Project performance measurements.

The trusted evaluator launches with an empty environment, a private working directory, a two-second CPU limit and a 128 MiB address-space limit. Before computing answers, Linux seccomp restricts it to memory management, timing and existing file descriptors. Socket creation, file open, fork and exec are denied. Failure to install the filter fails the trial. This boundary applies to the pure computation phase. The controller, Python startup and fixture implementation are trusted. The same-account dashboard, checkout and database are operator-only. This is **not a sandbox for arbitrary submitted Python**, a multi-tenant isolation guarantee or a tamper-proof grader against an operator.

For optional outer container isolation, configure `--image repository@sha256:DIGEST` before approval. The image must already exist locally and contain Python 3 and libseccomp. The controller invokes Docker with no mounts, network disabled, a read-only root, nonroot UID, dropped capabilities, no new privileges, a PID cap, one CPU and 192 MiB. Image pulling is disabled. No host socket, credential directory or Kubernetes config is mounted. This path fails closed if the image or runtime is unavailable. Request/deny behavior was tested; a successful image-backed launch was not validated in the build environment.

## Mock job gateway and MCP

Configure a campaign with `--target mock`, then approve it. The gateway runs on the controller host and simulates a remote worker using the same trusted evaluator. It is a contract test and does not contact lab hardware.

```sh
export ARC_MOCK_TOKEN="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
python3 -m arc_lab.gateway "$c"
```

The token is scoped to the one campaign bound at startup. Keep it outside files, manifests and command-line arguments. The loopback HTTP API accepts authenticated JSON POSTs at `/v1/check`, `submit`, `status`, `cancel`, `result` and `usage`. Inputs are respectively a method, a method, a job ID, a job ID, a job ID and an empty object. For example, the method object is `{"method":"index"}`. The gateway dispatches accepted jobs asynchronously. Request bodies and Authorization headers are not logged. Authenticated submission after a lost reply returns the original job. For the optional stdio MCP facade, install `requirements-mcp.txt` in a local venv and run `python -m arc_lab.mcp_server` with the same token. Tool schemas and validation share the operation definitions and the checked-in capability declaration.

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

The standalone test namespaces are no longer provisioned by production GitOps. Use the optional `arc-jobs` chart in a test cluster for this diagnostic. The [CPU worker review](worker-executors.md) and developer checks below use separate charts. Production evaluations run through the scheduler.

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

### Codex inference

ARC uses Codex App Server over private standard input and output. Each research
turn starts an ephemeral thread, including both mounted research slots, the
Podman planner and snapshot workers. The slots have separate pending journals.
Campaign chat can keep its own scoped thread warm across messages. A new
research turn does not inherit chat or another agent’s thread.

A terminal response with verified usage settles the reservation, including
failed work. Preserve the original journal when usage is unknown. Never rerun
the request to reconstruct a missing charge. Historical receipts keep their
existing event format. The credential-free, digest-pinned checkout rehearsal
under `runner/checkout-fixture` preserves its original supervisor protocol and
cannot run subscription work.

The launcher prefers its checksum-pinned Codex 0.173.0 standalone release over
the auto-updated `~/.local/bin/codex` symlink. If that symlink points to the
exact approved binary, it can also supply the release. Run
`./runner/preflight launcher-path` to see which binary passed verification.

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
correctness. Project evaluation and the k3s dispatcher are separate environments.

### Developer identity acceptance check

With the optional `arc-dev` chart installed in a test cluster, an operator can start one bounded
check using `python3 runner/developer/render.py | kubectl create -f -`.
Read its outcome with `kubectl -n arc-controller logs job/<returned-name>`.
The controller has no listener and requests a projected ten-minute API credential.
Only its container mounts the projection. It tests its authenticated identity,
creates, updates and removes one fixed tokenless Pod in arc-dev, and verifies
the Secret and cross-namespace denials. The Job expires after completion.

### Fixed Kubernetes developer CPU job

With the same `arc-dev` fixture and a trusted controller checkout, the operator runs `./arc setup dev-cpu --jobs 1`.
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

## Inspect live research

The topology highlights the latest research during planning, then the
claimed investigation while a worker or evaluator is active. The status
line identifies the role even when there are no graph nodes yet. Operator
actions stay in history. Research with no edges remains visible.

Use `repository.list`, `repository.search` and `repository.read` with
`full=true` to browse eligible text at the operation’s pinned base. This
works for registered evaluators as well as campaigns with dashboard checks.
Use `repository.refs` for branch and tag names. The optional `revision`
on list, search, history and read accepts an exact branch or tag, a full
commit ID or an unambiguous prefix of at least seven digits from recent
history. Use the full returned commit on later pages. A comparison never
changes the approved base or evaluator. The edit scope still limits which files may change. Protected material and
credentials remain excluded. Paged browsing checks the entire UTF-8 text
file (up to 2 MiB) before returning a page of at most 5,000 characters.
Continue with `next_offset`. Remote reads do not install build tools.

## Onboard a personal GitHub campaign

In **New campaign**, choose a repository, set a token budget and enter an objective. Open **Model and concurrency** to adjust inference settings. The campaign starts paused. Closing the form keeps a draft per verified repository in the current page until reload. Changing repositories clears all secret selections and allowed hosts. Recheck the access summary before creation. If repository verification fails, wait for the list to refresh.

 Automatic discovery records the pinned revision, a directory and document index, and up to 20 recent first-parent commit subjects. Oversized catalogues stay available through paginated repository tools. Discovery uses no inference. Choose the reviewed import to select document contents and a commit range yourself, or skip history. For a paused existing campaign without an import, select **Discover repository**. A failed read can be retried after checking GitHub App access.

Open **Chat about this** in the form or **Open setup chat** from the campaign overview to explore the project. Chat and research agents can list, search and read eligible files and inspect recent history over read-only MCP. Searches return a continuation offset, including when a content page has no matches. For a campaign, each new chat turn resolves the same research base as a new job, including when paused. The controller uses accepted commits first, then previous work or the configured base. Before first publication it can follow a clean upstream fast-forward with no evaluator changes. Chat never integrates a pending upstream change or activates a new evaluator. The running message stores the resolved commit with its transport for tool authorization and reconnects. Earlier read citations retain their original commits. Research turns can request broader project reads with `full=true`. Registered evaluators keep their approved workspace boundary. No tool expands write access.

Use **Generate objective** or **Draft evaluator** to draft a proposal. These actions include the current message. **Use in form** copies the suggestion for review. Save the form separately. **Save for review** records a review decision without installing an evaluator. To change research direction, select **Send as guidance** and submit the reviewed text. Ordinary messages leave the research plan unchanged.

 ARC builds each task workspace from evaluator paths, exact investigation targets chosen by the mastermind and inherited edits. The 4,096 file and 8 MiB limits apply to that task. Larger projects remain browsable through MCP. Existing explicit path restrictions stay in force until changed. File checks compare file contents. A correctness or performance claim that needs execution requires an isolated evaluator.

Chat counts against the budget. Only start after reviewing the scope and checks. Imported leads retain their provenance and remain unverified pending review. Once research is approved, ARC queues an analist review after the first continuing planning turn, subject to the campaign's allowance.

### Long chat reviews

Chat shows the current phase, elapsed time, tool calls and reported usage as the reply runs. **Stop reply** cancels a queued request or asks the running Codex turn to stop. Closing chat leaves the request running. Reopen it to see progress.

ARC renews the inactivity deadline on turn activity. After five minutes without progress, it asks Codex to stop and waits briefly for a receipt. Heartbeats alone do not renew the deadline. A one-hour Kubernetes deadline bounds the entire chat Job, including setup and warm reuse. Tool calls have no fixed count limit. ARC extends the reservation against available tokens as Codex reports usage and requests a stop when the allowance runs out. Usage arrives after model work, so actual charges can exceed an estimate.

A partial reply is kept for review. An interrupted request with no final receipt retains its reservation and cannot be replayed. New messages can use the remaining budget. Sending “continue” initiates a new paid turn with the previous interrupted request and available partial text. The service checks for a late receipt when idle. **Check usage receipt** requests another lookup against the original request and thread without starting inference. Never infer zero usage from a missing receipt.

**Available now** deducts recorded spend, chat holds and active research reservations from the effective limit. Admission rechecks the balance at send time. A lost acknowledgement triggers a read. Retry an unconfirmed message unchanged to reuse its request ID. **Refresh chat** retries a rejected read without resending a prompt.

During a controller restart the worker waits up to two minutes for a verified reconnection. **Reconnecting…** indicates that updates have stopped. **Recording usage…** means ARC has saved the reply and is settling its receipt. Do not resubmit while either is pending. See [database locks and recovery](database-locks.md) for the handoff protocol, remaining limits and failure tests.
