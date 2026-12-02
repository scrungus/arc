# Autonomous Research Centre

ARC runs bounded synthetic CPU experiments from a reviewed research contract and produces evidence you can replay. The working release has a deterministic planner, a separate evaluator process, a durable scheduler, a browser dashboard, and a loopback mock job gateway. A campaign brief is data. It cannot install an adapter or grant itself access.

## Start on Linux

Use a Git checkout, Git, Python 3.11+, and libseccomp.so.2. On an Apple-silicon Mac use the Linux VM for evaluation. The checkout must remain at the campaign's recorded revision while executing. No package install is needed for the CLI or dashboard. The optional MCP adapter needs the SDK in requirements-mcp.txt.

```sh
git clone https://github.com/scrungus/research-bot.git
cd research-bot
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

The planning adapter builds a read-only `codex exec --json --output-schema` invocation and validates its structured final message. It parses optional provider-reported usage and rejects failures, malformed results, timeouts and incomplete streams. For an opt-in operator-side session, configure a draft with `--planner-model MODEL --effort low --session-seconds 30`, review and approve it, then run `./arc plan CAMPAIGN --local-codex`. This permits one advisory proposal; it does not trigger a campaign. A launch reserves the session before dispatch, so an ambiguous exit cannot authorize a retry. Apply a reviewed proposal using `prioritize`. Provider balance remains unknown.

The local subprocess runner uses the same trusted operator account's subscription login, a fresh directory, an allowlisted environment, ephemeral mode, read-only sandboxing, disabled user configuration/rules, no API-key fallback, a process-group deadline and a 64 KiB output ceiling. It requires a documented blanket no-tools mode before starting inference. The inspected CLI did not advertise that mode. On that version the command deliberately stops at preflight. A logged-in CLI alone does not establish tool isolation. Tests exercised the subprocess path with a CLI double, never a real subscription prompt. Do not export ARC state or login credentials to campaign workers.

To stage a supplied Jev brief, run `./arc import /path/to/02-jev-semantic-database-research-prompt.md`. Review the draft. The bundled fixtures can exercise the framework but do not implement Jev. Before commissioning Jev, register its actual baseline, implement its evaluator and define synthetic or licensed data, gates and approved resource limits. No Jev brief was included in this checkout.

Keep the controller outside Kubernetes. The remote worker in this release is a loopback mock; a real GPU or SSH worker cannot be enabled by setting a hostname. A future lab adapter needs a dedicated identity, authenticated transport, typed benchmark-only inputs, an exclusive lease when needed and verified artifact return. JupyterHub is suitable for separate manual exploratory analysis. No GPU, paid service, external target, hardware-management capability or raw shell is registered.

## Verification

```sh
python3 -m unittest discover -s tests -v
```

The core suite uses only the standard library. With the optional MCP SDK installed it also exercises the actual MCP stdio handshake and a tool call through the HTTP gateway. See [development notes](DEVELOPMENT.md) for scope and remaining work.
