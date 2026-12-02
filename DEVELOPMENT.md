# Development record

## Decisions

1. Ship a vertical CPU path before connecting any model or GPU. The first two commits introduced the CLI, real measurements, an approval digest, SQLite reservations and end-to-end tests. The deterministic planner has two bounded candidates. Each candidate is data interpreted by trusted fixture code.
2. Keep evidence independent of the planner. A fresh Linux process evaluates controls and treatments. An actual seccomp denial test covers file opens, socket creation and process creation during computation. SHA-256 pins the evaluator, brief, capability declaration and raw evidence. Plans live in per-campaign Git histories. SQLite is authoritative for decisions.
3. Reuse the ledger for mock remote jobs. A campaign-scoped token authenticates the loopback HTTP gateway. The MCP SDK delegates through the same API. A check is advisory; submit reserves in an immediate transaction. A lost response is safe to repeat. An expired ambiguous job blocks the target.
4. Put Codex subscription access on the operator side. Build structured short sessions with explicit allowance, bounded output and no secret inheritance by experiment jobs. Fail closed on missing no-tools support, invalid results, provider errors and timeout. Mock tests do not imply a live model session succeeded.
5. Preserve small, readable artifacts. Export the original Markdown, manifests, summary, replay script, evaluator, measurements and confirmation evidence in a ZIP. Git revisions and hashes allow independent checks. Live adapters, data, credentials and runtime state are outside version control.

## Tested contracts

Run `python3 -m unittest discover -s tests -v`. Tests cover three synthetic briefs including a sensor-trace objective; CLI digest approval; reapproval; exactness, work and independent confirmation gates; actual export/replay; negative evidence and candidate Git snapshots; real seccomp denials; restart, pause, priority and stop; concurrent reservations; cancellation, expiry and duplicate suppression; missing/corrupt evidence; authenticated HTTP mock requests; an SDK-level MCP tool call; dashboard controls; Codex protocol parsing, sanitized subprocess environment, hard deadlines, size bounds and refusal when login/tool requirements cannot be met.

## Boundaries and remaining engineering

- The compiler preserves human prose and recognized sections. A new scientific domain needs an operator-reviewed evaluator and candidate implementation. ARC does not autonomously invent or execute arbitrary source patches. No literature ingestion or general-purpose code agent is enabled.
- Scheduling is finite and sequential per target. The two-candidate smoke protocol can finish below the trial ceiling. There is no unrestricted replication, multi-objective Pareto optimizer, automatic repair of experiments, provider quota estimator or cold-start model download.
- CPU limits apply per evaluator process. There are at most two evaluation processes per trial. Elapsed time in evidence includes interpreter and isolation setup; the per-seed timing measures the algorithm. Memory and syscall enforcement cover the evaluator, not the trusted Python controller. The source checkout and private local state must be protected by the operator.
- The mocked remote API runs in the controller trust domain; this is not validation of remote TLS, remote cancellation, physical power control or exclusive GPU metering. Arbitrary operator shell templates, infrastructure mutation and external targeting are unavailable.
- The confirmed subscription login is separate from live inference. A blanket no-tools guarantee or an independently reviewed equivalent is needed for the installed CLI; per-feature flags alone are insufficient evidence. No live agent or GPU run was performed.
- The Apple-silicon Linux VM and an actual preloaded container image were not available for a positive deployment test. Linux CPU tests ran on x86-64. No benchmark claim about Jev or a target GPU follows from the smoke results.
