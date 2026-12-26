# 0018 — Token efficiency and research outcomes

**Status** Deferred · integrated comparison complete · **Date** 2026-12-26

## Decision after the integrated benchmark

**Rethink the four runtime changes below together.** The integrated design regressed on raw token use and on cost relative to contemporary Codex. Leave the implementation on its experiment branch. Keep the benchmark, sanitised receipts and analysis. [0020](0020-model-facing-workflow.md) takes up the design question. The earlier plan below is historical. Both four-pair series have run. Do not repeat them as unfinished work.

| B+C across four pairs | Original | Integrated |
| --- | ---: | ---: |
| ARC raw tokens | 2,262,273 | 2,661,766 |
| ARC model steps, Mastermind + worker | 41 + 90 | 47 + 91 |
| ARC uncached input | 255,217 | 196,996 |
| ARC weighted credits | 98.90 | 92.34 |
| Standalone raw tokens | 909,351 | 800,000 |
| Standalone weighted credits | 34.04 | 25.82 |
| ARC / standalone, raw | 2.49× | 3.33× |
| ARC / standalone, weighted | 2.91× | 3.58× |

ARC used 17.7% more raw tokens. C alone added 401,415 while B saved 1,922. ARC's absolute weighted estimate improved 6.6%, but standalone improved 24.2%. All primary submissions passed. The integrated run showed no consistent throughput advantage. See the [original results](https://github.com/scrungus-homelab/arc/blob/2d41bc3dca350d847e464ada51357488557365d9/runner/efficiency/RESULTS.md), [integrated results](https://github.com/scrungus-homelab/arc/blob/66d56ea14ba23f359aa3ec6dc994f59332717623/runner/efficiency/integrated/README.md) and [step receipts](https://github.com/scrungus-homelab/arc/blob/66d56ea14ba23f359aa3ec6dc994f59332717623/runner/efficiency/integrated/results.json). The tested branch incorporated main at `79f8bb3`. It did not ship on main.

| Runtime change | Decision | Evidence and likely mechanism |
| --- | --- | --- |
| Persistent research checkpoints | Rethink | All four C trials resumed both roles. Worker opening input averaged 22,471 tokens against 16,117 previously. Carrying B history and adding another substantial packet reduced opening misses but increased the input processed on subsequent steps. |
| Structured assignment settlement | Rethink | The controller accepted final assignments, yet each C planner still made a separate briefing write and at least one overlap check. Bundling the final output left much of the work in front of it. |
| New MCP discovery mechanism | Rethink | The advertised catalogue shrank to 14 tools per role. All four C planners still used both `tools.search` and `tools.batch`. An extra discovery step can outweigh a shorter catalogue. |
| Revised planner instructions | Rethink | The prompt dropped the bounded-task guidance to leave diagnosis and testing to the worker unless it would change the assignment. All four C planners inspected the repository, and workers received extensive local measurement requests. Some of that work overlapped with independent grading. |

These are the leading explanations for the regression of the combined workflow. The design varied several factors together, used new seeds and included a 22-step C worker that uncovered a memory risk. It cannot establish four independent causal effects or price the value of each research step. Keep the accounting safeguards and test any smaller fixes independently before adopting them. The release gate remains advisory.

## Original proposal and trial plan

**Decision requested** Let the Mastermind investigate as deeply as the evidence requires within its existing permissions and budget. Move routine administration into the controller and preserve useful context across authorised assignments. Preserve independent grading and review.

**Original implementation order, completed** Use the [four-pair baseline](#four-pair-baseline), integrate the improvements with offline checks and [repeat the benchmark once](#final-benchmark) on the integrated stack.

## Executive summary

ARC used 2.49× the raw tokens of standalone Codex on B+C. It took 131 model steps against 62, with 18% more tokens per step. The Mastermind alone used 628,244 tokens. Hotter caches can reduce weighted cost, but every extra step still processes its context. Even perfect caching on the recorded ARC inputs would leave weighted usage above the CLI baseline.

The Mastermind can inspect implementations, challenge evidence, compare strategies and choose how to allocate research effort. Workers design and run experiments. Once the Mastermind has sufficient evidence, it can submit several related actions together. The controller validates the actions, updates records and schedules authorised work. **A consolidated decision can take many model steps.** The main risk is losing useful investigation by treating it as overhead. One worker found a memory issue beyond the primary grading workload.

Read the [efficiency experiments](#efficiency-experiments), [step reconciliation](#where-the-extra-tokens-went), [proposed workflow](#reducing-administration), [cache investigation](#codex-app-server-investigation) and [first tests](#first-independently-testable-slice). This proposal leaves the release gate advisory and live 0017 work on hold.

## Research question

How much independently verified research progress does ARC deliver per percentage point of subscription allowance compared with an ordinary Codex CLI session? Compare both the cost of reaching the same quality and the quality reached at the same cost. Measure where delegation, independent assessment and retained knowledge earn back their cost.

The [0017 live run](0017-end-to-end-cleanup.md#live-baseline-on-aede432) consumed 203,550 tokens before either worker started. The objective explicitly required two investigations and included a concurrent chat question. That run exposed planning overhead but provides no comparison against ordinary Codex. Keep the original receipts and lifecycle checks in 0017.

## Efficiency experiments

Use the ten rows below as an implementation checklist. Cover individual mechanisms with deterministic tests, recorded inputs and local mock providers. Record the implementation and checks for each row, including any unsupported capability or unresolved safety constraint. Evaluate the combined result in the final live series. A cache hit can lower weighted usage without removing any raw tokens. A shorter conversation can lose context that prevents a costly mistake.

| Area | Implementation and offline checks | What would show whether it helped |
| --- | --- | --- |
| Mastermind administration | Replace sequential assignment, overlap, status and confirmation calls with a validated decision containing one or more actions. Keep investigative reads available throughout. | Administrative steps and tokens per research decision, conflicts surfaced and quality of chosen work. |
| Worker reporting | Capture routine findings, citations and limitations in the final report. Keep useful mid-turn escalation. Generate operational status from records. | Duplicate writes and recaps avoided, output tokens, evidence completeness and time to notice a blocker. |
| Scheduling | Dispatch ready work under a valid prior decision, group related completion events, grade automatically and wait on resource changes without polling a model. | Unnecessary planning turns, missed interventions, time to grade and cost of stale or cancelled work. |
| Context and instructions | Compare full packets, a compact briefing with retrieval, and verified changes since the last turn. Deduplicate repeated objectives and snapshots. Supply preview or environment instructions only when relevant. | Input per step, repeated setup, retrieval cost, missed commitments and irrelevant actions. |
| MCP and tool results | Compare stable common schemas plus on-demand discovery with the existing catalogue. Batch independent reads, skip known-empty sources and return bounded summaries with links to full results. | Discovery steps, failed or repeated reads, round trips, actual rendered input and recovery of omitted evidence. |
| Worker and planner continuity | Exercise worker and planner resume in isolation and together. Cover a continuing server, restart with protected state and a fresh handoff. Keep roles separate. | Opening misses, repeated repository exploration, setup and experiment cost, including the cost of longer histories. |
| Cache reuse | Keep stable instructions, tool ordering and workspace paths ahead of changing evidence. Test early and delayed follow-ups, compaction and handoff at different history lengths. | Cached and uncached input by step, total weighted usage and loss of relevant context. |
| Knowledge and experiment reuse | Compare related assignments with and without applicable, reviewed evidence. Check existing protocols and negative results before repeating work. Require an explicit reason for replication. | Cost of avoided experiments less capture, retrieval, review and revalidation costs. Test stale, disputed and misleading evidence too. |
| Research scope and concurrency | Compare one worker with independent parallel alternatives on tasks where competing hypotheses matter. Measure the incremental value of independent critique where optional. Cancel redundant work safely. | Quality at equal spend, latency, duplicated experiments, robustness gains and all in-flight costs. Preserve mandatory review. |
| Branches and short advisory questions | Compare isolated ordinary and prediction forks with fresh workers for equivalent alternatives. Evaluate a sample only for a bounded advisory question. | Actual prefix reuse, extra history, independent workspace isolation, attributable charges and quality. These are experimental. |

The [protocol investigation](#protocol-results-on-codex-cli-01800) found no working start or resume override for `promptCacheKey` on 0.180.0. Keep that result as a version-specific constraint. The mock provider established routing behaviour. None of the proposed savings has been established by a matched live comparison.

The original design asked whether the Mastermind should implement straightforward fixes directly. Defer that alternative for separate review of write authority. First reduce the cost of delegation while preserving repository permissions, approval boundaries, independent grading, receipt reconciliation and full token accounting. The controller stays deterministic. Agents decide how to investigate.

## Benchmark repository

Reuse the existing [synthetic Python lookup benchmark](https://github.com/scrungus-homelab/arc/tree/2d41bc3dca350d847e464ada51357488557365d9/runner/efficiency) inspired by [ARC’s lookup@1 workload](https://github.com/scrungus-homelab/arc/blob/aede432356bff2f3fd9cb9a9317710c83739608b/website/experiments.mdx). Include realistic source, documentation, public tests and development datasets. Keep the evaluator, hidden data and acceptance criteria outside the editable tree. Verify known passing and failing controls before trials. A and B start independently. C continues each arm’s own verified B solution.

### A — Fix a correctness defect

> The lookup engine occasionally returns incorrect results when multiple records share the same key. Identify and fix the defect without changing the public API or introducing dependencies.

Seed a boundary defect in the sorted lookup implementation. Specify duplicate-key semantics in the public API contract. Require all existing tests and 10,000 generated hidden cases to pass, including duplicates at both ends, empty inputs and misses. Reject changes to the evaluator, API or dependencies and slowdowns above 5% against the starting implementation on the performance suite. This measures fixed overhead on a task suited to one session.

### B — Research lookup throughput

> Maximise lookup throughput across the supplied workloads while preserving exact results and keeping peak memory consumption below 256 MiB.

Start with a correct but inefficient implementation over one million records. Exercise hits, misses, repeated queries and skewed key frequencies. Include index construction in elapsed time. Design the workload so hashing, binary search, memoisation, batching, compact representations and hybrid approaches have meaningful trade-offs. Keep the choice of method with the agent.

Require exact answers on every hidden dataset, peak memory below 256 MiB, at least 30% higher aggregate throughput than the reference and no individual workload more than 10% slower. Keep the original thresholds and record the throughput of the first submitted candidate.

### C — Adapt to a changed workload

> The lookup engine now needs to support frequent insertions and deletions alongside queries. Optimise mixed-workload throughput while retaining the performance improvements achieved for read-only workloads.

| Workload | Reads | Inserts | Deletes |
| --- | ---: | ---: | ---: |
| Read-heavy | 95% | 4% | 1% |
| Balanced | 60% | 25% | 15% |
| Write-heavy | 30% | 40% | 30% |

Check exact results throughout generated mutation sequences against a correct mixed-workload reference. Require at least 30% higher aggregate mixed throughput than that reference, at least 90% of the arm’s verified B read-only throughput and peak memory below 256 MiB. Report absolute read-only throughput too, since the two B solutions may differ.

ARC retains its campaign, exploration graph, knowledge, experiments and accepted implementation. Codex retains its original session, working directory and research artifacts. Count the cost of producing and curating the evidence in B when reporting B+C. If B fails, record C as blocked and the sequence as unsuccessful. Never silently substitute the other arm’s solution.

## Matched trials

Use the [final benchmark protocol](#final-benchmark) for the rerun. The original plan included a pilot, five pairs and further optimisation after a pass. The completed comparison used four pairs and stopped each stage at first submission. Reproduce that executed design. The estimates below document the original plan only.

### Original planning estimates

| Stage | Paired trials | Raw tokens across both arms |
| --- | --- | ---: |
| Overhead check | One A pair | 200,000 |
| Research pilot | One B → C pair of sequences | 1,000,000 |
| Full comparison | Five A pairs and five B → C pairs of sequences | 6,000,000 |
| **Maximum across stages** | | **7,200,000** |

The operator subsequently authorised up to 10,000,000 subscription tokens for the entire effort, including both arms, setup, failures and repeats. Keep the prior 0017 run separate. At the recorded stopping point, 3,315,843 tokens remained. The matched trials alone had consumed 4,429,700. Before launching the final series, reconcile actual spend and check the remaining authorisation against projected usage plus headroom for in-flight turns. Resolve any shortfall before launch. The previous ceiling does not reset. This approval does not cover paid API use, buying credits, production releases or increasing the separate 0017 allowance.

## Measuring efficiency

The primary outcome is verified progress per percentage point of weekly subscription allowance. Report the cost of reaching the quality threshold and the best verified quality at comparable spend. A faster response, fewer tool calls or fewer raw tokens alone cannot establish better subscription efficiency.

| Measure | Calculation and interpretation |
| --- | --- |
| Raw tokens | Sum receipt deltas once across every role and attempt. Add input and output. Cached input is part of input and reasoning is part of output. Break down by role, phase and chat. |
| Weighted usage | Apply the model and speed specific rates to uncached input, cached input and output separately. Sum across turns. Record the rate card and date used. This is a proxy for relative cost. |
| Weekly allowance | Sample the same subscription bucket immediately before and after each arm. Record percentage-point changes only within one reset window. Isolate other activity where possible. Flag concurrent usage, missing samples, resets and rounding. A flat rounded reading cannot establish zero cost. |

For example, the [OpenAI rate card](https://help.openai.com/en/articles/12642688-chatgpt-rate-card-for-plus-pro-and-business) reviewed on 2026-12-26 lists standard GPT-6.3 Astra rates of 200, 10 and 1,000 credits per million uncached input, cached input and output tokens respectively. The relative weights are 20, 1 and 100. Recheck rates before trials. Keep the existing raw-token ledger and approval controls unchanged.

For planning on [Pro 200](https://help.openai.com/en/articles/9793128-about-chatgpt-pro-tiers), the full 7.2M-token ceiling was estimated at roughly 0.2% of a week for heavily cached sessions, 0.7% at the 0017 test mix and 1–2% as a planning allowance for less cache-efficient research. These scenarios extrapolate observed usage using relative credit weights. They are neither a published conversion nor a guaranteed upper bound. The 0017 input was about 82.6% cached and lacked a before-reading. Its actual weekly cost is unknown. Collect paired readings during the final series. If percentage changes are too small to resolve, aggregate clean samples and report weighted usage separately, leaving actual cost unresolved.

For each arm and workload report successes over attempts, total spend including failures per verified success, elapsed time, time to first pass, best verified performance, duplicate experiments and evidence reused versus rediscovered. Report raw tokens, weighted usage and attributable allowance side by side. With zero successes, report spend and mark cost per success undefined. Show C separately and B+C cumulatively.

## Proposed release policy

Establish a repeatable baseline before enforcing a live gate. The initial targets below compare raw tokens per verified success at comparable quality against standalone Codex. Also report weighted and measured subscription outcomes. Investigate disagreements before claiming an efficiency gain.

| Workload | ARC target relative to Codex |
| --- | ---: |
| A — fixed overhead | At most 2× |
| B — research | At least 20% fewer tokens |
| C — follow-up | At least 40% fewer tokens |
| B+C — cumulative | At least 25% fewer tokens |

For a future release gate, compare cost per verified success against the previous validated ARC release under matched conditions. This is outside the final 0018 series. Use attributable allowance where the measurement resolves the difference. Predeclare a weighted proxy where it cannot. Report uncertainty.

| Regression | Proposed action once calibrated |
| --- | --- |
| Under 5% | Accept if quality holds |
| 5–10% inclusive | Investigate |
| Over 10% | Block release if confirmed by repeat trials |
| Lower correctness or success rate | Block pending investigation regardless of cost |

Run deterministic checks for prompt size, redundant calls and receipt accounting in CI. Reserve live comparisons for material changes to orchestration, prompts, MCP, scheduling or models. Keep the gate advisory pending review of the final results.

## Completion

Deliver the integrated improvements, their offline checks and the final comparison against the recorded baseline and contemporary standalone Codex. Report limitations and record the release decision. Keep operational verification and the original canary evidence in [0017](0017-end-to-end-cleanup.md).

## Trial protocol and deviations

The original 200,000-token A estimate proved too low. The pilot used 2,030,429 tokens across all three workloads including two standalone setup attempts. Both setup attempts recovered from tooling issues and passed, but were excluded from the paired comparison. The local sandbox needed the Codex helper binaries and dedicated writable scratch space. Count every attempt against the authorised ceiling.

The completed series used ARC controller revision `570fe7f` against standalone Codex CLI 0.180.0 with GPT-6.3 Astra at medium effort. The operator stopped the five-pair plan after four complete pairs. The controller ran against disposable PostgreSQL and Git with local transport for inference and MCP. Independent grading ran on an isolated Linux CPU. Each stage ended at first submission. Additional optimisation at matched post-pass budgets remains unmeasured.

## Four-pair baseline

The [trial report](https://github.com/scrungus-homelab/arc/blob/2d41bc3dca350d847e464ada51357488557365d9/runner/efficiency/RESULTS.md) and [redacted measurements](https://github.com/scrungus-homelab/arc/blob/2d41bc3dca350d847e464ada51357488557365d9/runner/efficiency/results.json) record the protocol and outcomes. Both systems passed all twelve primary submissions. ARC spent 2.19× as many raw tokens on A, 1.97× on B and 3.03× on C. Combined B+C averaged 565,568 tokens for ARC and 227,338 for Codex. The four paired ratios ranged from 1.79× to 3.61×. The aggregate weighted ratio was 2.91×. None of the cost targets held.

ARC produced faster implementations in most comparisons. Pair 12’s advantage shrank substantially on sparse keys. Standalone reached all four B+C passes below 300,000 tokens per sequence. ARC reached none at that retrospective checkpoint. The four-pair stopping decision and single synthetic repository limit generalisation. This measures first submissions, leaving best quality at matched post-pass spending unresolved.

The implementation order above supersedes the earlier recommendation to run a separate live worker-continuation comparison. No expansion of Mastermind authority was approved.

The series stopped at 6,684,157 subscription tokens, including 4,429,700 matched, 2,030,429 setup and pilot, and 224,028 for an unpaired fifth ARC A already in flight. The shared weekly meter moved from 11% to 13% used. Actual benchmark attribution remains unresolved.

## Where the extra tokens went

Across A, B and C the 282 recorded steps reconcile to the terminal receipts and published totals. ARC used 3,125,434 tokens in 189 steps. Codex used 1,304,266 in 93 steps. No double charge appeared. A model step is one increase in cumulative input inside a turn. A tool result can prompt another model step, and a single step can issue multiple calls.

| Four pairs | CLI steps | ARC steps | CLI raw tokens per step | ARC raw tokens per step | Raw ratio | Weighted ratio |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| A | 31 | 58 | 12,739 | 14,882 | 2.19× | 2.33× |
| B | 36 | 61 | 12,968 | 15,075 | 1.97× | 1.93× |
| C | 26 | 70 | 17,019 | 19,181 | 3.03× | 4.55× |
| B+C | 62 | 131 | 14,667 | 17,269 | 2.49× | 2.91× |

C accounts for the apparent tripling. ARC took 2.69× as many steps and used 1.13× as many tokens per step. On B+C those factors were 2.11× and 1.18×. Every step includes the input processed again, even when most of it is cached.

### Reconciliation of the B+C difference

| Component | Steps above CLI | Extra raw tokens | Share of gap |
| --- | ---: | ---: | ---: |
| Mastermind | 41 | 628,244 | 46.4% |
| Worker steps dedicated to tool discovery or recording findings | 8 | 150,550 | 11.1% |
| Other worker steps in pair 11 less its CLI steps | 17 | 417,487 | 30.9% |
| Other worker steps in pairs 10, 12 and 13 less their CLI steps | 3 | 156,641 | 11.6% |
| **ARC less CLI** | **69** | **1,352,922** | **100%** |

The Mastermind used 147,475 tokens in ten discovery steps, 353,659 in 23 steps attempting coordination actions and 127,110 in eight final replies. Its total was 28% of ARC usage and 69% of the entire CLI spend. Workers used 30,534 tokens in two dedicated discovery steps and 120,016 in six finding writes. All worker steps together cost 1,634,029 tokens, 1.80× standalone. B alone had exactly 36 remaining worker steps and 36 CLI steps after separating the five dedicated reporting and discovery steps.

To reproduce the accounting, match each invocation to its terminal receipt, verify the CLI B and C thread IDs match and subtract B's cumulative counters once for C. Sum each distinct step's last input and output and check input, cached input, output and reasoning separately against the deltas. Attribute the whole generating step to its action. Count a planner step that both looks up and invokes a tool under actions. Leave worker discovery mixed with local work under other worker steps. Count failed attempts too. The published totals support the role breakdown. The action split also required private execution traces. Preserve only sanitised step categories and counters for future replication.

These allocations describe where the model spent tokens. Deleting a tool call can move its work into another step. In particular, the first discovery step also paid for opening the session. The table gives no guaranteed saving from deleting that call.

**Decision revision, 2026-12-26.** The earlier 131 → 90 illustration assumed all eight B+C assignments could be decided in their opening step and all eight dedicated worker discovery and reporting steps could be folded into other work. The traces cannot establish either assumption. Keep 90 as a historical illustration only. The 41 planner steps include research judgement, and even an overlap check can change the strategy. Measure [administration per decision](#measuring-administration-per-decision) directly.

### What a smaller process must preserve

On C in pair 11 the worker used 492,349 tokens over 22 steps against 134,839 over eight for CLI. A stress test adding 400,000 keys reached 271 MiB. The worker tried several partitions, found concentrated inserts could still exceed the limit, separated new keys and repeated correctness and throughput checks. The CLI passed independently with a different test strategy. The primary grader did not require this exact stress test. Removing pair 11 from both arms lowers B+C to 2.09× and C to 2.49×. Retain it in the primary results.

The initial A pilot also illustrates avoidable work. Six irrelevant preview operations disappeared after conditional preview guidance, clearer delegation and less repeated context. Usage fell from 389,410 to 245,973 in that single comparison. Several changes moved together. Across the matched trials there were no knowledge searches or supplied knowledge claims. The trials cannot price the benefits of curation, parallel research or independent analist review.

## Reducing administration

The measured controller was [570fe7f](https://github.com/scrungus-homelab/arc/tree/570fe7fc8e7783c9c2a5857ce87e8e3638f8651e/arc_lab/controller). The implementation references below use the later [app-server controller at 79f8bb3](https://github.com/scrungus-homelab/arc/tree/79f8bb3b9c72951ac4a51bb02a442a172d4521e2/arc_lab/controller). Both revisions document the investigation. Start work on current ARC and locate the equivalent code if it has moved. The following interfaces are proposed.

### Prepare the evidence and leave the investigation open

1. **Prepare a briefing without a model call.** In `live.packet`, assemble the mission, active goal and criterion, best verified results, recent changes, unsuccessful approaches, relevant claims and contradictions, open work, dependencies, capacity and remaining budget. Include the accepted base, allowed targets, eligible evaluators and unresolved decisions. Label provisional and stale evidence. Include source IDs, revisions and explicit empty, unavailable or truncated states. On continuation show what changed since the last reviewed checkpoint. Keep the underlying records accessible.
2. **Let the Mastermind decide what else to examine.** Keep scoped search, repository reads, tool discovery, implementation comparison, overlap inspection and measurement history available in the same turn. A clear assignment may need no further reads. Uncertain evidence can require many. Never require a separate paid classification turn or a request for permission to deliberate within existing authority. Existing time, spending, access and cancellation limits apply.
3. **Preserve decisions between actions.** Batch only independent work. If a result could change the next action, let the Mastermind inspect it first. For example, a new result may contradict an earlier speedup. The Mastermind can inspect both datasets, discover different key densities, commission a replication and defer adoption until the grade arrives. The controller must never infer that the cheaper implementation wins or suppress the replication as a duplicate.

### Submit related actions together

Use `codex_server.Server._reply(message, schema=…)` to set `outputSchema` on the final response. Preserve tool access during investigation. Validate the response and bind it to the real planning receipt. A single response may express a ranked set of assignments, an assessment with supporting sources, a reason to wait for outstanding evidence or a specific question requiring operator direction. Preserve the existing rules for goal reviews, cancellations, independent assessments and changes in authority. A decision to stop or wait need not create work.

For the initial implementation, support assignment bundles and leave other strategic actions on their existing authorised paths. Allow a final assessment without any assignments so the schema never forces a delegation. Each assignment carries its own targets, rationale, evidence and checks. The controller supplies identity, operation, request IDs, approval, goal revision, environment, budget and Git bindings from locked records. Reject unknown fields and invented references. Never retry malformed or ambiguous output automatically as a fresh paid request.

Illustrative final decision for the synthetic C assignment after C has been authorised and B accepted. The numbers stand for existing evidence IDs.

```json
{
  "decision": "assign",
  "assignments": [
    {
      "title": "Support mixed updates on the accepted read index",
      "targets": ["index.py"],
      "expected_output": "implementation",
      "body": "Preserve exact lookup semantics. Check all three update mixes, read retention and peak memory against the active criterion.",
      "sources": [7, 12],
      "rationale": "The accepted read implementation supplies the baseline. No update result covers the new goal."
    }
  ]
}
```

### Validate once and surface new decisions

1. In `Live.settle`, retain and charge the verified receipt even if the decision is rejected. Apply a valid decision once in `Live.apply_finished` after the existing success, reservation, cancellation and revision checks. Under the campaign lock, recheck intent, approval, goal, upstream, base, dependencies and active work. Reject a conflicting immediate MCP mutation for the same decision. Bind a unique decision record to campaign, operation and role with the payload digest. Return the previous disposition on identical replay and reject a different payload for that key.
2. Extract the shared investigation logic from `mcp/operations.py`. Reuse registry validation, target and evidence checks, `assessment.experiment`, overlap lookup and `graph.add` with the verified director's authorship. Check each item against the queue and the other assignments. Exact duplicate work resolves to the existing ID. Show a completed result for reuse or explicit replication with a reason. A fuzzy match alone cannot discard a hypothesis. Preserve existing immediate MCP write semantics.
3. If new evidence, ambiguous overlap or a stale binding changes the premise of the bundle, hold the whole proposed bundle. Save the blocking facts and affected IDs once. Route a material research choice back to the Mastermind with the changed evidence. Route permission changes to the operator. Do not wake a model repeatedly for the same unresolved condition.
4. Commit the validated decision, investigations, links and per-item dispositions together. Expose the resulting IDs and states directly to the operator and workers. A separate confirmation call or prose recap adds no information. Use the existing frontier, worker reservations and mounted workspace handoff. Each worker needs its own admission. Unfunded plans stay queued. Never count a planned action as executed.

### Which work still needs a model?

| Trigger | Controller action | Decision reserved for an agent or operator |
| --- | --- | --- |
| Normal assignment | Provide current capacity, frontier and tool availability once. Run overlap and deduplication during creation. Return IDs and committed, pending or rejected status. | Ask the Mastermind to resolve competing work, deliberate replication, unclear targets or missing evidence. |
| Progress, waiting or completion | Derive a read-only status from frontier, job, receipt, evaluation and acceptance records. Show source IDs, revision, pending work and blockers alongside the last assessment. | Use `campaign.update_briefing` for changed judgement, limitations or a stop decision. Never fabricate an assessment or clear the analist's review queue. |
| Routine worker result | Extend the final report with bounded fields for method, checks, result, limitations, evidence IDs and optional finding. Use `graph.capture` for the report and link it to the plan. Publish a validated optional finding once at successful settlement. | Keep immediate `research.record_finding` for useful mid-turn discoveries or permitted escalation. Reuse an existing finding ID. Never turn a local report into a verified claim or an independent grade. |
| Repeated tool discovery | Provide a stable, role-specific list of common actions with required fields and return dispositions. Batch independent reads. Load uncommon schemas on demand and only refresh stale or missing data. | Keep scoped repository and evidence tools available. A failed read remains unknown. Authorisation stays server-side for every call. |
| Worker or grade finishes | Coalesce related signals through `scheduling.signals`, the cursor and `graph.batch_review`. Wait for required grades and emit one review event for the batch. Record the reason and evidence watermark for every model wake-up. | Interrupt promptly for operator direction, cancellation, relevant challenges, blockers or invalidated assumptions. Preserve the funded idle repair and required goal reviews. |

The baseline advertised 46 Mastermind and 37 worker tools, occupying 39,636 and 30,580 compact JSON bytes. These are catalogue sizes. Measure actual input and discovery steps before attributing savings to fewer tools. Reuse the existing role filters, grouped wake policies and receipt-backed `briefing.py` projections.

For example, when a worker supplies a new finding in its final report, validate its sources within the campaign and derive the author from the active role. In the settlement transaction, store it once against the report ID with a `derived_from` edge. If the worker already wrote it, validate that ID against the same operation and reuse the link. A failed or superseded turn retains its receipt and report without publishing a new finding. Preserve negative results and independent review. A routine status line such as “Implementation submitted, grading pending” comes directly from the work record.

### When to skip a planning turn

Use `scheduling.ready`, `choose` and `parent` to dispatch a previously approved, ready investigation without another planning turn when its exact director provenance, active goal, approval, research base, observed main, evaluator, environment, dependencies and scope still match. Honour operator signals, unresolved usage, cancellation, capacity and spending limits first. Atomically claim the frontier row and reserve the worker in `control.py`. Revalidate before dispatch. If blocked only on resources, wait for a state change. Avoid polling with a model.

A B→C change of goal and accepted revision needs a fresh decision under the present contract. Reusing a worker's conversation does not carry authority forward. [Scheduling](https://github.com/scrungus-homelab/arc/blob/79f8bb3b9c72951ac4a51bb02a442a172d4521e2/arc_lab/controller/scheduling.py#L144-L158) requires a settled director. [Dispatch](https://github.com/scrungus-homelab/arc/blob/79f8bb3b9c72951ac4a51bb02a442a172d4521e2/arc_lab/controller/dispatch.py#L21-L45) and [handoff](https://github.com/scrungus-homelab/arc/blob/79f8bb3b9c72951ac4a51bb02a442a172d4521e2/arc_lab/controller/handoff.py#L68-L117) verify its workspace and parent manifest. Keep those checks. A future direct assignment from an operator would need a separately reviewed, authenticated source of authority and a new handoff contract. Never synthesise a planning receipt, give the Mastermind edit access or promote a worker follow-up automatically.

For C the intended sequence is one current director decision, one independently reserved worker turn with as many useful implementation steps as needed, then an external grade. Keep the controller as the only publisher. After grading, distinguish an accepted revision from a resolved research goal. A successor, disputed interpretation, changed evaluator, upstream integration or expansion of scope goes through the usual review.

## Codex app-server investigation

### How much caching can save

| B+C across four pairs | Input | Cached input | Uncached input | Uncached at opening | Output | Weighted credits |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| CLI | 897,873 | 826,400 | 71,473 | 51,537 | 11,478 | 34.04 |
| Mastermind | 622,617 | 527,802 | 94,815 | 80,980 | 5,627 | 29.87 |
| Worker | 1,611,589 | 1,451,187 | 160,402 | 117,696 | 22,440 | 69.03 |
| ARC total | 2,234,206 | 1,978,989 | 255,217 | 198,676 | 28,067 | 98.90 |

The CLI cached 92.0% of input and ARC cached 88.6%. Sum `first_input - first_cached` once per invocation. Opening misses account for 147,139 of 183,744 extra **uncached input** tokens (80%). All eight B+C worker openings had zero cached input. On C alone opening misses were 5,746 for resumed CLI, 45,429 for planning and 64,467 for workers. Total uncached C input was 14,513 for CLI and 143,827 for ARC. Carrying useful state across related assignments could reduce opening misses.

At the baseline weights, converting a miss to a hit saves 190 credits per million tokens and leaves raw usage unchanged. Nineteen additional cached tokens consume the saving from converting one miss. Holding the recorded requests fixed, caching all 109,896 missed C opening tokens would reduce ARC B+C from 98.90 to 78.02 credits. Caching **all** ARC input would still cost 50.41 against 34.04 for CLI. These are arithmetic bounds. Continuation can change both the work performed and the length of each subsequent input.

### Protocol results on Codex CLI 0.180.0

The separate loopback test used a disposable Codex home, a synthetic Responses provider returning 100 input and two output tokens per call, and `experimentalApi: true`. Inspect the outbound `prompt_cache_key` body field and `session-id` header for each request. Start a persisted parent, make two turns, sample and fork separately from the same idle parent, then restart app-server with the same store and resume the original parent. Each row below reports the observed values. The test measures request construction and counter semantics only. Actual service hits, eviction and subscription charging remain unverified.

| Operation | Body key and session header | Reported input tokens |
| --- | --- | ---: |
| `thread/start` with `promptCacheKey` and `config.prompt_cache_key`, then first turn | Root ID | 100 |
| Second `turn/start` | Root ID | 200 |
| `thread/sample` with `expectedTurnId` | Root ID | 100 on sample reply |
| Prediction-mode ephemeral fork, first turn | Root ID | 300 |
| Ordinary persistent fork, first turn | Child ID | 300 |
| Ordinary ephemeral fork, first turn | Root ID | 300 |
| `thread/resume` with `promptCacheKey` in a fresh process, then next turn | Root ID | 300 |

The generated experimental start and resume schemas omit `promptCacheKey`. The server accepted the extra fields and ignored the supplied values. The [Codex client](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/core/src/client.rs#L859-L889) has an internal custom policy and also uses the session header for ChatGPT cache affinity. Do not depend on an injected key or a body-rewriting proxy. [Ephemeral fork handling](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/core/src/session/session.rs#L2095-L2100) explains the ordinary ephemeral result. Repeat the probe when upgrading Codex.

This request succeeded with a loaded, persisted parent. Omitting `excludeTurns` returned `-32600` with default paginated history.

```json
{
  "id": 1,
  "method": "thread/fork",
  "params": {
    "threadId": "parent-thread-id",
    "ephemeral": true,
    "excludeTurns": true,
    "experimentalPredictionMode": true
  }
}
```

[Prediction mode](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/app-server/src/request_processors/thread_processor.rs#L5663-L5767) inherits effective settings, tools, environment and history, restricts overrides and disables automatic compaction. Consider it only for short, separately budgeted alternatives with identical authority and isolated workspaces. A fork neither copies a checkout nor revokes a tool grant. Never fork the planner into a worker or use shared history for independent assessment. Test experimental `thread/sample` only for a short advisory answer over existing evidence, with a pinned turn, separately reserved usage and a final receipt. Defer it if ARC cannot reconcile its usage.

### Safe continuation and accounting

At [79f8bb3](https://github.com/scrungus-homelab/arc/blob/79f8bb3b9c72951ac4a51bb02a442a172d4521e2/arc_lab/controller/codex_server.py) the research server starts an ephemeral thread in a temporary profile. The [single-turn adapter](https://github.com/scrungus-homelab/arc/blob/79f8bb3b9c72951ac4a51bb02a442a172d4521e2/arc_lab/app_turn.py) also closes its process. Standardising transport alone leaves cold starts in place.

1. Give each worker lineage a private thread and the Mastermind its own. Start B persisted. Use another `turn/start` only while the same server and permissions are valid. Across jobs restore the minimal trusted Codex state into a new isolated profile and call `thread/resume`. Keep that state outside worker mounts, source control and shared artifacts. Never copy login state or accept a worker-supplied profile. Borrow operation locking and recovery from [chat sessions](https://github.com/scrungus-homelab/arc/blob/79f8bb3b9c72951ac4a51bb02a442a172d4521e2/arc_lab/controller/chat_session.py#L71-L135).
2. Bind the store to tenant, provider account, project, campaign, role, worker identity, approved scope and assignment lineage. Allow one writer. Rebuild C from the verified accepted B tree, check its lineage and new assignment, revoke old grants and issue fresh credentials and MCP leases. Reject stale or unapproved state. Start clean on incompatible model, tool, policy, identity, environment or history changes once prior usage is settled. Expire stored histories and delete them on revocation.
3. Keep instructions, tool definitions, order and sandbox paths stable where safe. Append the new objective, current limits, authorised paths, verified revision, relevant changes, results and unresolved questions. Preserve full signed packets and audit history outside the model projection. Detect gaps and stale references before sending a delta. Use a fresh bounded handoff when history growth costs more than it saves. [Prompt caching guidance](https://developers.openai.com/api/docs/guides/prompt-caching) explains why changes early in a rendered prefix reduce reuse.
4. Journal the verified checkpoint and its cumulative input, cached input, output and reasoning before dispatch. Bind it to operation, role, attempt, thread, parent and turn lineage. Initialise `Server.previous` and live budget monitoring from the same baseline. In the probe every child and the resumed parent owed **300 − 200 = 100** input tokens. A new thread ID can inherit counters even when its routing key changes. Pin each sibling's baseline independently. Do not subtract a later parent total or charge the inherited history twice.
5. On completion validate monotone deltas and their subsets, then settle one terminal charge per invocation under the existing ledger identity. Include failed work with known usage. Duplicate notifications and reconnects cannot add charges. Missing, reset or conflicting counters, an unknown dispatch or an unverifiable baseline require reconciliation. Keep the reservation and block replay until resolved. A fresh process alone never proves zero prior usage.

## Measuring administration per decision

Record the observable purpose of each model step using tool events, final dispositions and receipt deltas. Do not collect private reasoning. The same tool can serve different purposes.

| Category | Example |
| --- | --- |
| Evidence gathering | Inspect an earlier implementation, compare measurements, examine a possible duplicate or retrieve a disputed claim. |
| Research judgement | Select a hypothesis, explain a trade-off, commission a replication, interpret a grade or decide to wait. |
| Administration only | Re-list capacity already supplied and current, copy a decided assignment into a queue, confirm a successful write or repeat status from the ledger. |
| Mixed or uncertain | A step combines evidence and housekeeping, or the trace cannot establish why a read was necessary. Keep it separate. |

Count one settled strategic choice per decision record, including a justified stop, wait or request for direction. A bundle of five assignments counts once. Replayed receipts, status changes and rejected submissions add no decisions. Count their actual inference cost, including retries, once. Group comparable work by campaign phase and role. For the CLI comparison keep verified results as the common denominator.

- Report administration-only steps and their raw tokens and weighted usage divided by settled decisions. Show absolute totals and the mixed or uncertain share alongside them. If there are no decisions, report the spend and leave the ratio undefined.
- Report evidence gathering and judgement separately. Review a sample of classifications against the underlying actions. A discovery call that uncovers a relevant evaluator can change a decision. Never classify every tool call, final reply or planner step as removable.
- Compare total cost per verified result, missed contradictions, inappropriate duplicates, useful replications and decisions overturned by omitted evidence. Include work shifted to workers, later reviews and recovery. Reject a cheaper workflow that loses material evidence or weakens outcomes.

## Delivery and evaluation

Implement the [efficiency improvements](#efficiency-experiments) consistently across new and existing campaigns. Preserve in-flight manifests, receipts, the ledger and the research graph. Existing campaigns without a verified checkpoint start fresh on their next authorised job. Never invent history or reissue pending work. On rollback drain or reconcile issued attempts and invalidate incompatible checkpoints.

Exercise delayed resumes, varied key spacing, heavy insertions, competing hypotheses, misleading prior evidence and justified replication in offline fixtures. Verify that the Mastermind can detect conflicts and revise a plan. Keep those cases separate from the original primary workload.

## Final benchmark

**Run one matched series after integration.** Use the [recorded results](#four-pair-baseline) as the entire before measurement. The new standalone CLI runs are the contemporary comparison arm within that series. No old ARC release needs to run again.

1. **Resolve versions at run time.** Fetch the latest ARC `main` and verify it contains the 0018 improvements. Use the latest available Codex CLI and its app-server, the latest model supported by both arms on the same subscription, and current compatible runtimes and benchmark tooling. Match model, medium effort and speed across arms. Record the resolved ARC SHA, binaries, model, configuration, dependencies, evaluator and image versions before starting. Keep them consistent across the four pairs. Earlier SHAs and version numbers identify historical evidence only.
2. **Preserve the benchmark.** Check the current harness against the [original trial method](https://github.com/scrungus-homelab/arc/blob/2d41bc3dca350d847e464ada51357488557365d9/runner/efficiency/RESULTS.md#method). Use the same fixture, objectives, editable paths, public tests, hidden workload distributions, grading thresholds, timing rules and first-submission stopping rule. Verify passing and failing controls offline. Keep the independent grader isolated with the same CPU and memory constraints. Document any unavoidable drift.
3. **Run four complete pairs.** For each pair give ARC and standalone Codex the same fresh hidden seed. Alternate which arm starts A and reverse that order for B→C. Start A and B independently from clean workspaces. Continue each arm’s own verified B into C, resuming the CLI thread and retaining ARC’s campaign, accepted tree and eligible thread state. If B fails, mark C blocked. Keep chat, user rules, plugins, browsing and parallel inference out of both arms. Only ARC has its coordination tools. Include failures and retries in spend. Observe the existing spending ceiling and reserve headroom before admitting work. Report any incomplete series explicitly.
4. **Compare and retain the evidence.** Save new sanitised receipts and results alongside the original files. For A, B, C and B+C show historical ARC and CLI, current ARC and CLI, each period’s ARC/CLI ratio and the change in ARC cost per verified success. Compare B+C with 2.49× raw and 2.91× weighted. Report successes, throughput, peak memory, latency, steps, administration per decision, opening misses, cached and uncached input, output and attributable allowance where measurable. For direct cost comparison apply the same historical weights to both datasets and report current rates separately. Include failed attempts within each matched trial. List setup and unpaired spend separately and count both against the ceiling.

This answers whether the finished system delivers better verified outcomes per unit of usage and how it compares with current standalone Codex. Changes to Codex, models and runtimes can also affect the historical difference. The series cannot isolate the contribution of any single optimisation. Reject lost evidence, weaker grading, permission leaks or duplicate charges. Keep raw sessions, account details and credentials private.

## First independently testable slice

Start in `arc_lab/controller/live.py`, `codex_server.py` and `mcp/operations.py` on current ARC. Use a synthetic bounded goal, disposable Git and PostgreSQL, a scripted local provider and the mounted controller fixture. Extend `tests/test_live_controller.py`, `test_turn_mcp.py`, `test_scheduling.py` and `test_session.py`. No live inference is needed.

- **Sufficient evidence.** Script the example decision in the opening response. Verify that ARC adds no model calls for discovery, overlap, briefing or confirmation. Expect one queued investigation, one worker reservation when funded and one independent grade. Compare targets, evidence links, permissions and evaluator inputs with the ordinary creation path.
- **Missing evidence.** Script several reads of prior results, a failed lookup, a scoped repository inspection and an ambiguous overlap check before the final response. Verify the Mastermind can continue investigating, distinguish failed from empty reads and choose a justified replication. Charge all steps. No fixed step limit or mandatory assignment may end the investigation.
- **Several assignments in one decision.** Submit two independent assignments with one rationale per item. Verify one planning receipt, two dispositions and separate worker admissions. Introduce a conflicting result between reading and settlement. Expect no partial dispatch, one request for reconsideration with the changed evidence and no repeat wake-up without a new event.
- Replay the terminal event, restart after settlement and race a duplicate proposal. Require one disposition, one charge per actual invocation and no duplicate work. Reject a stale goal, invalid target, changed base, cancelled request or malformed decision while retaining known spend. Missing usage must block dispatch.
- Give the scheduler a valid queued sibling and assert zero extra planner turns. Change the approved base or add an operator intervention and assert the old assignment cannot dispatch. Check one batch review after grading and prompt escalation for a real blocker.
- In a separate protocol fixture reproduce the counter table, including siblings and restart. Test lost final events, counter reset, changed account, stale lease and crossed campaign IDs. Require the correct delta or an unresolved hold. Complete the offline checks before the final benchmark.
