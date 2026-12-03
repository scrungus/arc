# Campaign-local source and worker environments

The serial commission accepts `--accepted-source DIRECTORY` together with
`--enable-worker-task jev-cli-arity --worker-backend codex-snapshot`.
Each campaign gets a separate local Git ref. The first admission starts at
the registered product commit. Each later admission stages all regular
tracked files at its accepted base. Only the registered argument-guard edit
in `src/main.rs` can pass. Neither the worker nor the compiler receives the
campaign Git directory or independent grader.

After the CLI exits, the controller compares the complete stopped workspace
against the admitted tree. A separate offline rootless container runs
`cargo check --offline --locked` with the registered Rust image and verified
vendor files before the artifact is submitted for independent evaluation.
The feedback-enabled profile also exposes a no-argument `cargo_check` tool
during the worker turn. It permits two checks of up to 35 seconds each. An
offline compiler container reads that job's tree and returns at most four
Rust error codes and line numbers. The worker can edit again before submission.
The worker CLI receives neither a shell nor a container-engine socket. The grader rebuilds and tests the assembled tree, then
checks valid, missing and surplus CLI arguments before publication.

Run `bash tests/accepted-tip-podman.sh` on the prepared rootless fixture
host for a credential-free serial rehearsal. The script uses a synthetic
crate, a loopback issuer, two actual CLI workers and a disposable ledger.
The commission uses a fixture mastermind and an isolated local issuer. The separate async fixture is described below. If a process dies during grading and no
verified receipt was committed, the job remains in grading for reconciliation.
A committed passing receipt can finish publication after interruption.

## Environment review

The controller journal supports pending proposals containing the current
digest, proposed revision digest and rationale. Its operator decision API
accepts a separately verified revision and evidence digest, records the
decision, and checks that the active revision still matches the proposal.
Existing job bindings remain pinned. The launcher rejects any active
revision it cannot implement. A proposal can never execute a Dockerfile.

The review command below supports the registered baseline-to-feedback transition. Any expansion of credentials, network, permissions or host access requires separate authorization.

## Async accepted-source rehearsal

Run `bash tests/accepted-tip-podman.sh async` on the prepared fixture host.
With the snapshot worker backend, `--worker-only --accepted-source DIRECTORY`
and a digest-pinned async policy select the fixed accepted Rust catalog. Declare
policy dependencies for `arity-primary`, `arity-alternative`, `crate-lint` and
`resolve-arity`. The last action is offered only for one outstanding matching
conflict. The offer pins its journal identity and patch digest. A resolution
consumes a new worker admission. An ambiguous interrupted grade still requires
reconciliation. The fixture blocks each first worker at the loopback issuer
until its peer arrives, exercises conflicting and disjoint edits, checks the
resulting Git tree, and replays the completed commission.

## Operator activation

An existing baseline campaign can expose `--offer-environment-review` in a
serial mixed commission with the accepted arity worker. The sole proposal
offered requests the registered offline Cargo feedback revision. Inspect or
decide a pending proposal from the reviewed release checkout.

```sh
python -m campaigns.jev.environment_review "$BASE" "$STORE" list
python -m campaigns.jev.environment_review "$BASE" "$STORE" approve \
  --proposal "$ID" --reason "$REASON" --release "$REVIEWED_COMMIT"
```

Approval runs two synthetic workers through the real pinned CLI in a fresh
checkout of the reviewed commit. Activation requires an independently graded
commit and a receipt bound to a fresh challenge and the proposed profile digest.
A concurrent profile change invalidates the approval. Existing jobs retain
their bound revision. Rejection takes the same proposal ID and reason.

When a clean merge needs rebasing, the journal keeps the candidate and verdict
on the worker's original base, then records the separate assembled-tree grade.
A failing assembled invariant leaves the accepted ref unchanged even if both
workers' individual grades passed. For operator approval the rootless smoke
also runs a locked offline build and the named `operator_probe::locked_binary_runs`
integration test in the pinned Rust image. That test runs the compiled binary
and emits its completion marker only after checking its output.
