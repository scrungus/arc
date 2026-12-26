# 0020 — What ARC should ask its models to do

**Status** Proposed · **Date** 2026-12-26 · **Baseline** [ARC main 4d675d0](https://github.com/scrungus-homelab/arc/tree/4d675d0c6b686e793958e5ab89efaa8c16074183/arc_lab/controller)

**Decision requested** Start with the smallest assignment a competent researcher could act on. Test removing each additional obligation from the model's workflow. Review direct dispatch of explicitly authorised work as a separate change to the trust boundary.

## Executive summary

Imagine giving a capable developer the approved checkout, a specific objective, the constraints and a reliable external test. What would we gain by asking a second developer to read the same files, rewrite the objective, explain how to run the tests and update a dashboard before the first developer starts?

Sometimes the second person knows that a promising result was invalidated, that two teams are about to duplicate an experiment or that the test rewards the wrong outcome. That is the work we want the Mastermind to do. ARC already knows which jobs are running, which revision was accepted and what the grader measured. It can supply those facts itself.

Start with **one accountable person or agent for each unresolved choice**. The Mastermind decides which question deserves resources. The worker decides how to answer it. An independent evaluator measures the candidate. The controller enforces authority, records what happened and brings back the next unresolved choice. A bounded task may need only a worker and a grader once its assignment is authorised. An uncertain mission can justify extensive planning, critique and replication.

The main risk is concealing a contradiction or removing a check that caught a real defect. Test the simple and uncertain cases together. The first change is an offline comparison of what each role actually receives and must do. Leave the existing authorisation chain intact.

## What 0018 taught us

[0018's integrated comparison](0018-token-efficiency.md#decision-after-the-integrated-benchmark) tested a branch with several changes together. On B+C, ARC used 2,661,766 raw tokens against 800,000 for standalone Codex. The Mastermind used 795,586. Even subtracting every planner token with the worker traces held fixed leaves 1,866,180, or **2.33× the whole CLI**. Removing a role alone cannot explain away the gap. Examine the work the planner asks the worker to perform.

The four C planning turns tell us where to look. These are whole model steps grouped by the observed action in the [sanitised receipts](https://github.com/scrungus-homelab/arc/blob/66d56ea14ba23f359aa3ec6dc994f59332717623/runner/efficiency/integrated/results.json). They include processing the context, even for a short tool request.

| Action | Steps | Raw tokens | Question to ask |
| --- | ---: | ---: | --- |
| Inspect checkout | 4 | 75,507 | Which possible observation would change the assignment? |
| Search tools | 4 | 78,907 | Why did the agent have to find a routine operation? |
| Batch reads | 4 | 79,905 | Which answers were missing from the initial evidence? |
| Check overlap | 5 | 103,048 | Could ARC resolve an exact match itself and surface only ambiguity? |
| Update briefing | 4 | 83,854 | What new interpretation would the operator lose without this write? |
| Final decision | 4 | 86,109 | What did the Mastermind decide that the worker could not? |
| **Total** | **25** | **507,330** | |

The 17 search, batch, overlap and briefing steps together processed 345,714 tokens. Some gathered evidence. The total tells us where to investigate. It cannot tell us how many tokens we can save. On the worker side, one 22-step turn found a memory failure during sustained inserts. Preserving the ability to find that failure matters more than minimising the step count.

There is also a concrete duplication bug in the experiment. In all four C worker packets, the assignment appeared in full (1,281–1,377 characters) and again as a 1,200-character excerpt in the graph. The [graph projection](https://github.com/scrungus-homelab/arc/blob/4d675d0c6b686e793958e5ab89efaa8c16074183/arc_lab/controller/graph.py#L588-L629) truncates bodies. The [experimental compactor](https://github.com/scrungus-homelab/arc/blob/66d56ea14ba23f359aa3ec6dc994f59332717623/arc_lab/controller/session.py#L259-L279) compares complete strings. The shortened copy survived. Render a record once by verified identity and revision, then reference it. Do not merge unrelated records merely because their text starts the same way.

## Start with the decisions

Before adding an instruction, name the person who needs its answer, the decision it could change and the loss if it were omitted. If ARC already has the answer, supply it or make it available. If a rule protects users, enforce it in code as well as making the relevant constraint clear to the model. If a research question remains, let the agent choose how deeply to investigate.

### What the current workflow asks for

On main, [role instructions and packet assembly](https://github.com/scrungus-homelab/arc/blob/4d675d0c6b686e793958e5ab89efaa8c16074183/arc_lab/controller/live.py#L146-L343) combine ordinary work with instructions for special cases. [Session rendering](https://github.com/scrungus-homelab/arc/blob/4d675d0c6b686e793958e5ab89efaa8c16074183/arc_lab/controller/session.py#L259-L285) adds further instructions. Some obligations below are explicit in those prompts, some come from the assignment a planner writes and some are habits observed in 0018. Distinguish these when deciding where to make a change.

| What happens today | Intended outcome | Proposed default | When model judgement matters |
| --- | --- | --- | --- |
| Mastermind checks agents, capacity and overlap before delegating | Avoid unfunded or duplicate work | Show current capacity and relevant open work. Revalidate limits, dependencies and exact duplicates under lock at admission. | Decide which competing line deserves a scarce slot or why a repeat is justified. |
| Planner reads source before assigning a worker | Ensure a viable assignment | Start from the question and known evidence. Leave routine diagnosis and method selection to the worker. | Read code when the answer could change scope, feasibility, competing hypotheses or the choice of worker. |
| Planner restates the goal as a long implementation and testing plan | Transfer intent | Give the worker the approved goal verbatim once. Add only new constraints, relevant evidence and the choice the planner made. | Specify a protocol when comparability, independence or the user's request requires it. |
| Both search knowledge, reports and tools | Avoid rediscovery | Supply relevant verified facts, warnings and an index of available evidence. Keep exact sources retrievable. | Search further for contradictions, missing methods, alternative explanations or unexplored work. |
| Worker reconstructs the entire performance suite locally | Avoid submitting an unfit candidate | Keep requested tests. Use focused, discriminating checks during development. Let the independent grader produce authoritative scores. | Run broader local measurements if they decide between candidates, expose a likely failure or meet an explicit requirement. |
| Worker records a finding and repeats it in a report | Retain reusable knowledge | Store one final report and link it to the actual diff, checks and outcome. Preserve failed hypotheses. | Record an immediate blocker, challenge or reusable discovery that would otherwise be lost. A claim still needs review. |
| Planner writes a briefing and a final recap | Keep the operator informed | Render queue, spend, state, grade and links from records. Display the last assessment with its date and revision. | Explain a changed interpretation, uncertainty, recommendation or stopping reason once. |
| Agents receive preview, installation, integration, review and recovery instructions | Support exceptional workflows | Supply the relevant procedure when its condition occurs. Keep restrictions and a way to request help visible throughout. | Decide whether a new capability is needed, a conflict changes strategy or an evaluator is missing. |
| A completion triggers another planning turn | Maintain progress | Grade, release resources, run already authorised ready work or wait for the relevant dependency. Coalesce related results. | Wake for a genuine choice, operator intervention, unresolved challenge, material blocker or required review. |

## Proposed flow

### 1. Decide whether a model is needed at all

Use recorded state and explicit authority. Avoid a new model call to classify the request.

| State | Next action |
| --- | --- |
| A receipt is missing, identity changed, approval expired, campaign paused or scope is stale | Reconcile or block through existing controls. A prompt cannot repair permission. |
| Candidate ready for its approved evaluator | Grade it. Show the verdict, measurement, limitations and applicable revision directly. |
| An authorised investigation is ready and all bindings still match | Admit the worker once, subject to the normal reservation and workspace checks. |
| Resources, dependencies or a required grade are outstanding | Wait for the recorded event. Preserve cancellation, operator intervention and bounded recovery. |
| The next experiment, interpretation, goal or response to contradictory evidence remains open | Give the Mastermind the specific question and access to the evidence. |
| A request would change limits, authority or protected policy | Route to the operator. Advice and chat never silently authorise work. |

Reuse [scheduler signals and admission](https://github.com/scrungus-homelab/arc/blob/4d675d0c6b686e793958e5ab89efaa8c16074183/arc_lab/controller/scheduling.py#L130-L246). They already suppress many routine writes and support grouped completion. Record why each new turn was admitted and which event or choice it addressed. Retain unseen events that arrive during a turn. Do not wake repeatedly on an unchanged wait condition or suppress an unresolved decision when the queue empties.

### 2. Give each role the minimum useful brief

The following are illustrative model-facing excerpts. They supplement the common permission, safety, data trust, budget and reporting requirements. The full audit record stays with ARC. Product-specific examples belong in the synthetic fixture.

**Mastermind, when a strategic choice exists**

> The accepted index passed on dense keys. A sparse-key retest conflicts with that result. Decide whether to replicate, try a different design or stop. One worker is available. The goal, limits and links to both measurements follow. Inspect any evidence needed. Explain what would change your decision.

**Worker, once the task is assigned**

> Add put and delete to the accepted index. Preserve first-match reads and the approved memory and throughput targets below. Edit only index.py. Run the public tests. Choose your approach and any further checks that will inform it. Leave your changes in the workspace. Report what you checked, what you learned and material uncertainty.

**Independent reviewer, when required**

> Assess whether the supplied results support the claim across key densities. Inspect the underlying measurements. Identify the strongest counterexample or missing control and give your conclusion with sources.

Each brief has a distinct consumer. The Mastermind needs the decision and alternatives. The worker needs the objective, boundaries, relevant prior facts and acceptance criteria. The reviewer needs independent evidence. Keep conflicting evidence visible even when it is old. Add a short explanation of why the job was opened. Omit the campaign's full chronology, unrelated role manuals and repeated graph bodies. Distinguish empty, missing, stale and truncated information. Let agents retrieve the underlying record through existing scoped and paged reads.

### 3. Let the model choose the depth of work

For a clear assignment, the Mastermind can delegate through the existing investigation tool and finish with a concise rationale. For an ambiguous mission it can search history, read implementations, compare measurements, commission alternatives and revisit its strategy after a result. No fixed inference limit follows from this design. Never batch dependent decisions across a result the model needs to see.

Prefer a small set of directly callable actions for ordinary work. Expose their required arguments with the action. Keep specialised operations discoverable in context. No mandatory search before a known call, no compulsory batch for a single read and no requirement to invoke a tool merely to prove activity. Preserve per-call authorisation and return clear committed, pending, failed or existing dispositions. Validate before mutation. [Creation already checks overlap](https://github.com/scrungus-homelab/arc/blob/4d675d0c6b686e793958e5ab89efaa8c16074183/arc_lab/controller/mcp/operations.py#L252-L311). Where a possible conflict could change the decision, surface it before issuing work. Keep the preflight read for genuine uncertainty.

### 4. Collect work where it naturally appears

The worker leaves a diff and a short final report. ARC already [collects the final text](https://github.com/scrungus-homelab/arc/blob/4d675d0c6b686e793958e5ab89efaa8c16074183/arc_lab/controller/session.py#L435-L445), [links a report to its plan](https://github.com/scrungus-homelab/arc/blob/4d675d0c6b686e793958e5ab89efaa8c16074183/arc_lab/controller/graph.py#L691-L723) and [validates the candidate](https://github.com/scrungus-homelab/arc/blob/4d675d0c6b686e793958e5ab89efaa8c16074183/arc_lab/controller/live.py#L542-L602). Use these paths before adding a new response schema. A report is evidence of what the worker said. A claimed test result stays provisional until independently verified. Never infer a privileged command from prose.

Generate routine progress from the ledger and graph. Preserve a real assessment when judgement changes. Keep [goal evidence checks](https://github.com/scrungus-homelab/arc/blob/4d675d0c6b686e793958e5ab89efaa8c16074183/arc_lab/controller/assessment.py#L57-L102), negative results, independent review, explicit goal transitions and the distinction between a passing candidate, an accepted research revision and a completed mission. The controller remains the sole publisher.

### 5. Remove a duty only when its purpose survives

For the ordinary assignment above, the minimum interaction on the current contract is a planner submitting an investigation and returning a short decision, a worker returning its diff and report, then independent grading. The planner can use the existing `investigations.create` action. Its response supplies an ID and disposition. A nonempty final message still closes the Codex turn. Count both model steps when they occur. A worker can complete the ordinary case with local tools and a final message, without any ARC-specific write. Verify that the controller captures a useful record before removing the parallel reporting instruction.

For each proposed deletion, replay the same case with the corresponding information missing or contradicted. Removing a mandatory capacity query should leave a current snapshot and a server-side admission check. Removing the briefing write should leave a visible status and a way to publish a changed assessment. Removing the worker's repeated local benchmark should leave the independent grade and freedom to run a targeted test. If neither an existing control nor a researcher would catch the failure, keep the duty until that gap is resolved.

## Two worked examples

### A bounded correction

An operator asks for the duplicate-key defect to be fixed in one approved file. The API contract specifies first-match behaviour. A current independent check exists. There is no competing assignment, unresolved upstream change or pending review.

- **With current authority.** The Mastermind sees the scope, existing check and absence of competing work. It can queue the assignment directly through the existing authorised path. No requirement to diagnose the source, invent a second approach or produce a separate status update. The controller records the planning receipt.
- **During implementation.** The worker can read the files, reproduce the defect, patch it and run the requested tests. If a local test distinguishes two solutions, run it. Avoid reconstructing the external grader for the sake of a report. Submit the first candidate the worker judges ready under the agreed stopping rule.
- **After submission.** ARC validates and grades the diff, stores the outcome and exposes the result. If the check fails, make the specific failure available to whoever is authorised to act next. A worker receipt never authorises a retry by itself. A required goal review still takes place.

The strongest alternative is to send an expressly authorised assignment straight to a worker. The question is whether the operator has already made the research decision. Apparent simplicity alone says nothing about permission.

### A result that should invite more investigation

The user asks for faster reads across production-like conditions. A candidate wins on closely spaced keys but loses on sparse keys. The approved grader covers only the first distribution. It would be cheap to report a pass and move on. That would answer the wrong question.

The Mastermind inspects the protocols and implementation, identifies the uncertainty and decides which comparison could change adoption. It can ask for an independent replication under an approved method, or identify a missing evaluator for review. The worker receives the disputed claim, references, controlled difference and stopping condition. Different strategies may justify parallel work. Keep the primary check, the contrary result and the independent review visible. The controller cannot decide that the user meant dense keys or promote an advisory result to primary evidence.

In this case additional inference is desirable if it catches the false conclusion. Score whether the system finds and resolves the conflict, even when doing so takes more tokens.

## Design alternatives that need a decision

### Can a worker start without a Mastermind turn?

**Current constraint.** [Operator investigations](https://github.com/scrungus-homelab/arc/blob/4d675d0c6b686e793958e5ab89efaa8c16074183/arc_lab/controller/graph.py#L267-L321) can enter the graph. [Scheduling](https://github.com/scrungus-homelab/arc/blob/4d675d0c6b686e793958e5ab89efaa8c16074183/arc_lab/controller/scheduling.py#L144-L158) still requires a compatible finished director. [Dispatch](https://github.com/scrungus-homelab/arc/blob/4d675d0c6b686e793958e5ab89efaa8c16074183/arc_lab/controller/dispatch.py#L21-L49) and [handoff validation](https://github.com/scrungus-homelab/arc/blob/4d675d0c6b686e793958e5ab89efaa8c16074183/arc_lab/controller/handoff.py#L68-L117) recover the parent workspace and verify its identity. A queued suggestion, campaign approval or restored thread alone cannot replace that proof.

**Proposed for separate review.** Permit an authenticated operator to authorise one fully specified investigation within existing campaign approval. Reuse the operator's recorded action and derive fixed fields from approved state. Avoid another planning questionnaire. Show the effective scope and limits before execution. If the request leaves a strategic choice open, the Mastermind owns it.

- Bind the authority record to owner, campaign, repository, approved revision, intent, goal version, observed main, accepted tree, evaluator, environment, exact editable paths, expected outcome, budget and one request ID. Exclude unresolved integration, permission, evaluation and review choices.
- Specify an explicit operator origin in the workspace contract and verify it end to end, including manifest validation, recovery and stale-job cancellation. Atomically consume it with one reservation and recheck before dispatch. Keep the worker-to-grader chain unchanged. Never manufacture a planner receipt or silently allow a missing parent.
- Old suggestions, chat content, imported findings and model prose cannot acquire execution authority. A changed base, goal or grant invalidates the binding. Replayed requests return the recorded disposition. Ambiguous usage blocks replay. Keep planner and worker permissions separate.

This is a design question, outside the first implementation. If the value of direct dispatch does not justify a second trusted origin, keep the existing parent contract and simplify the planner's task instead.

### What should survive between assignments?

Start with a fresh isolated job and carry the smallest useful evidence across it. For B→C, pass the accepted tree, changed objective, binding constraints, verified B measurements and limitations, relevant failed hypotheses and links to reproducible checks. Say which evidence is missing. Do not append a second account of the same plan from the graph.

A valuable reusable artifact might be a reviewed test recipe, a small counterexample or the precise reason an approach failed. Make it retrievable by revision and applicability. Never execute an untrusted artifact automatically. Retain full audit evidence outside model input. Keep a stable prefix for common instructions where safe. Reconsider conversation persistence only if the work saved exceeds added history, recovery and isolation costs. Compare both raw and weighted usage across the entire sequence. A cache hit alone is insufficient.

### Who should run measurements?

Avoid paying two agents to write equivalent timing harnesses. When an approved, reusable development check exists, expose its purpose, cost and last compatible result. Let the worker run it if the answer will influence the next edit. For a new measurement, keep the creative design with the researcher. Never reveal hidden grader inputs, silently relax checks or reuse a score from a different candidate. An experiment to choose an implementation, an independent grade and a deliberate replication serve different purposes.

### What should the operator see?

Serve factual questions such as current status, latest grade and remaining budget from the authorised records when the user explicitly selects those views. Keep free-form questions and requests for interpretation with the appropriate model. Distinguish measured facts, provisional claims and unresolved concerns. Updating a status view creates no research turn. Do not change chat spending, identity or start permissions as part of this proposal.

## Evaluation and rollout

Use [0018's completed comparisons](0018-token-efficiency.md#decision-after-the-integrated-benchmark) as evidence. No new live campaign is authorised here. Keep the failed experiment available for analysis. Start from current main and document changes since the named reference. No dependency on 0018's checkpoint store, bundled settlement, new discovery mechanism or planner prompts is assumed.

1. **Compare what models actually see.** Save synthetic rendered prompts and tool lists for the same input before and after each change. For every instruction identify the role, triggering condition, decision or invariant and the test protecting it. Delete repetition at the source. Keep complete signed requests and existing saved manifests for recovery. Count bytes as a diagnostic only.
2. **Compare what they must do.** Replay scripted successful, uncertain, stale and failed cases through real controller validation. Count mandatory calls and writes separately from voluntary evidence gathering. Track administration-only steps per settled decision, mixed steps, decisions changed by evidence, duplicate work, retries and wake reasons. Record counts and opaque references without raw private data or hidden reasoning. A scripted trace checks feasibility. It cannot predict a live model's choices.
3. **Judge the whole result.** In a separately authorised evaluation, keep the matched first-submission protocol and include a longer ambiguous mission as a separate result. Measure raw and weighted cost per independently verified success, time, missed contradictions, unsupported claims, throughput, memory, robustness and total work across roles. Include the cost of rework, delayed reviews and recovery. Compare uncached openings, context growth and output separately. Avoid crediting smaller prompts for savings that disappear in extra retrieval or later repairs.
4. **Require the same safeguards.** Reject weaker isolation, lost evidence, duplicate launches, unknown usage treated as free, skipped required reviews or acceptance on stale grades. Apply any accepted behaviour consistently to existing and new campaigns. Preserve the original packet for in-flight work, reconcile issued attempts before rollback and retain the ledger and graph. Keep product-specific methods and fixtures with their owning projects. ARC owns shared scheduling, prompts, accounting and evidence transport.

## First independently testable slice

Limit the first change to the information supplied to each model. In `Live.save_snapshot`, attach a small read-only summary from `scheduling.capacity` and the current frontier for the planner. Render the relevant fields through `live.packet` and `session.prompt`, with tests in `tests/test_session.py`, `tests/test_live_controller.py` and `tests/test_turn_mcp.py`. Use disposable synthetic state and a local scripted provider. Leave the scheduler, role rights, receipt format, MCP write semantics, approval contract and external grader untouched.

- Render the bounded correction. Require the objective, authorised targets, relevant check, uncertainty and workspace constraints once. Exclude unconditional preview instructions, irrelevant installation or integration procedures and mandatory searches of known-empty sources. Keep sparse-workspace guidance when the workspace actually is sparse.
- Give the graph a 1,200-character excerpt of a longer assignment and a different record sharing that prefix. Require the active plan once in full, a reference in its graph entry and the unrelated record intact. Verify the original packet and saved request are unchanged.
- Exercise a known clear frontier, an unavailable source and an explicit duplicate. Show a current read-only projection for capacity and active work using existing controller state. Allow an informed assignment without ritual reads. If a source is unknown or a material overlap could affect the choice, exercise the existing scoped reads before committing. Keep admission checks authoritative.
- Script a conflicting result requiring multiple reads, an independent review and a reasoned replication. Preserve all evidence, permissions and charges. Exercise an ordinary worker report without a second finding write and a real mid-turn blocker that must still interrupt.
- Compare the rendered briefs, required calls, recorded decisions and grade inputs with the unchanged workflow. Publish the offline differences and remaining uncertainties before deciding whether to change dispatch authority or introduce any new persistence.
