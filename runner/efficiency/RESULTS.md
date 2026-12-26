# ARC 0018 · First-submission comparison

26 December 2026 · Four completed pairs · GPT-6.3 Astra, medium

**Standalone Codex reached the quality thresholds more cheaply in every pair.** ARC delivered faster implementations on most workloads. The improvement fell well short of the extra cost. Treat this as an architectural diagnostic on a small lookup library. Keep efficiency advisory for releases.

## Results

Both systems passed all 12 primary submissions each, including the public tests. Each row is the mean per verified success. Time covers model invocations including tool execution. Weighted costs are relative estimates. B+C counts a completed sequence once.

| Task | Codex tokens | ARC tokens | ARC / Codex | Target | Weighted ratio | Seconds, Codex / ARC |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| A · duplicate fix | 98,729 | 215,790 | 2.19× | ≤2.00× | 2.33× | 54 / 94 |
| B · faster reads | 116,712 | 229,901 | 1.97× | ≤0.80× | 1.93× | 61 / 103 |
| C · mixed updates | 110,626 | 335,667 | 3.03× | ≤0.60× | 4.55× | 47 / 145 |
| B+C | 227,338 | 565,568 | 2.49× | ≤0.75× | 2.91× | 108 / 248 |

B+C used 909,351 tokens and 34.04 weighted credits for Codex, versus 2,262,273 tokens and 98.90 weighted credits for ARC. At a retrospective 300,000-token checkpoint all four standalone sequences had passed. No ARC sequence had passed. This comparison uses only the first submitted candidates. It cannot say how well either system could optimise further with the same remaining budget.

| Pair | Codex B+C | ARC B+C | Cost ratio | ARC / Codex read throughput B | ARC / Codex mixed throughput C |
| --- | ---: | ---: | ---: | ---: | ---: |
| 10 | 182,172 | 474,443 | 2.60× | 1.03× | 0.99× |
| 11 | 236,913 | 855,428 | 3.61× | 1.19× | 1.23× |
| 12 | 266,955 | 477,017 | 1.79× | 1.48× | 1.73× |
| 13 | 223,311 | 455,385 | 2.04× | 1.04× | 1.18× |

Median B throughput was 1.86 million reads/s for Codex and 2.15 million for ARC. Median C throughput was 282,400 and 335,253 mixed operations/s respectively. C also delivered 1.86 million and 2.12 million reads/s respectively. All timed workloads include index construction.

**Sensitivity.** On a second CPU, regrading the saved candidates with key spacing 1,009 instead of 3 reduced pair 12’s ARC read speedup over reference from 2.27× to 1.28×. That solution used direct addressing for dense keys and a different index for sparse keys. Two paired retests gave 1.46× and 1.42× for ARC, against 1.49× and 1.47× for Codex. The initial miss of the 1.30× threshold was unstable. All other sparse checks met their thresholds. The saved C timing is diagnostic even where the initial sparse B missed. Include varied key densities in future primary tests.

## What drove the difference

1. The Mastermind used 628,244 tokens on B+C, 28% of ARC spend. Even removing every planning token from the ledger leaves 1,634,029 worker tokens, 1.80× standalone. That subtraction holds the existing worker traces fixed. A redesigned agent could behave differently.
2. Standalone took 62 model steps on B+C. ARC took 41 planning and 90 worker steps. On C alone the median opening input for resumed Codex was 15,637 tokens with 14,194 cached. ARC opened two sessions with median inputs of 15,390 and 16,040. Median cached worker input at startup was zero. Total uncached C input was 143,827 for ARC against 14,513 for Codex.
3. Across A, B and C the agents made 12 investigation assignments, 12 briefing updates, 9 finding records and 4 overlap checks. There were no knowledge searches or supplied knowledge claims. C inherited the accepted code and research context. The results cannot establish savings from curated knowledge, independent analist review or parallel work. A recorded finding alone does not demonstrate reuse.
4. The Mastermind and worker MCP catalogs contained 46 and 37 tools (39,636 and 30,580 bytes in compact JSON). These are advertised schema sizes. The initial input measurements do not support counting every schema byte as a prompt token. Test discovery changes separately.

**Next experiment.** Prioritise continuation of the same worker on a related assignment, with a fresh authorization, verified revision, same identity and campaign, explicit invalidation on policy or environment changes, and receipt deltas. Preserve independent grading. Then test a single implementation turn for bounded work under separate design review. Do not grant the Mastermind write access on this evidence. Keep 0017’s live research runs paused pending that decision.

## Method

- The controller revision was `570fe7f` on `b0bab38`. The primary grader and synthetic fixture are in `54a2604`. Both arms used Codex CLI 0.180.0 with GPT-6.3 Astra at medium effort on the same subscription. No chat, user rules, plugins, web browsing or parallel inference. Only ARC had ARC MCP tools.
- Start from the three files created by [the trial commands](README.md) and the same objective. Both arms may edit only `index.py`. A and B start independently. After B passes, resume the CLI thread with its checkout, or update the same ARC campaign with its accepted B revision and graph. Each ARC stage used a new Mastermind and worker. The first candidate submitted for independent grading ends the stage. Both arms could experiment before submission.
- Pair IDs 10–13 use seeds 15060, 15377, 15694 and 16011. ARC goes first for A on even IDs and for B→C on odd IDs. The seeds vary values and operations, while all primary timed datasets share one key spacing. Use fresh hidden seeds for future comparisons.
- The local ARC harness used the mounted controller test fixture, disposable Git and PostgreSQL, real inference and the MCP registry connected to the controller via a local socket. A local job adapter replaced cluster transport. Each arm ran in isolated macOS working directories with writable scratch space. Independent grading ran Python 3.11 on Linux in network-disabled rootless Podman, with a 256 MiB limit and a fixed CPU. Take the median of five CPU timings per workload including construction. The grader shares a Python process with the submitted code, so this measures cooperative solutions. It is unsuitable as an adversarial security boundary.
- A checks first-match semantics and performance against a correct implementation. B measures four read distributions over a million records. C measures three update mixes and compares read throughput to that arm’s B. Public tests are visible. The grader source, seeds and generated inputs were withheld. The objectives stated the performance targets.
- Count input plus output once, including cached input and reasoning respectively. Verify the CLI thread identity before subtracting the B cumulative receipt from C. The weighted proxy uses 200, 10 and 1,000 credits per million uncached input, cached input and output respectively from the [OpenAI rate card](https://help.openai.com/en/articles/12642688-chatgpt-rate-card-for-plus-pro-and-business) reviewed on 2026-12-26. It estimates relative cost only. The weekly meter is rounded and shared with other activity.
- [Redacted measurements](results.json) reproduce the aggregates. They contain no raw conversations or candidate source. The offline tools prepare, grade and report. They do not launch paid work or reproduce the local account and job adapter.

## Setup and pilot

The setup attempts and pilot consumed **2,030,429 tokens** before the five pairs. Two standalone setup attempts used 271,641 of these while resolving sandbox helper and scratch access. All attempts count toward the operator’s ceiling. Exclude these runs from the comparison because the setup changed.

In the first ARC A pilot the agents attempted six unnecessary preview operations for a Python library. The session instructions told them to launch a preview server. Making that conditional, clarifying delegation and reducing repeated context coincided with zero preview attempts and a change from 389,410 to 245,973 tokens. Planning fell from 157,651 to 70,338. Standalone A used 116,280 on the revised setup. This was a single before-and-after observation with bundled changes. It cannot establish the causal saving of any individual change.

## Stop and accounting

The original plan specified five pairs. After reviewing four consistent cost differences we stopped the series early. The fifth ARC A was already underway and passed, consuming 224,028 tokens. Its standalone counterpart and both B+C arms were never started. Exclude that unpaired result from all tables.

The 4,429,700 paired tokens, 2,030,429 setup and pilot tokens and 224,028 unpaired tokens give **6,684,157 out of 10,000,000**. No further calls are queued. The account meter moved from 11% to 13% used during shared activity. Its reset timestamps also varied by a second. Attributable weekly allowance remains unresolved.
