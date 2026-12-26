# ARC 0018 integrated benchmark · 26 December 2026

**All 24 first submissions passed. Standalone Codex used fewer tokens in every pair.** ARC used 3.33× as many raw tokens and 3.58× the weighted credits on B+C. The [historical comparison](../RESULTS.md) was 2.49× and 2.91× respectively. Four pairs cannot isolate the effect of any individual change.

Across all tasks ARC's raw spend rose from 3,125,434 to 3,575,635 (+14.4%). Its weighted estimate fell from 139.74 to 135.70 (−2.9%). The main regression was C. All four follow-ups resumed both roles, yet C used 401,415 more tokens in aggregate. The final C worker alone used 552,545. Even excluding that entire pair, the other three B+C sequences averaged 2.94× their matched CLI cost.

## Cost per verified success

Means include all invocations in each matched trial. B+C counts each sequence once. Tokens include cached input. Weighted figures are estimates using the same standard-speed weights in both periods. The [OpenAI rate card](https://help.openai.com/en/articles/12642688-chatgpt-rate-card-for-plus-pro-and-business) listed 200, 10 and 1,000 credits per million uncached input, cached input and output tokens respectively.

| Task | Pairs | CLI tokens | ARC tokens | Raw ratio | Target | Weighted ratio | ARC raw change vs historical | ARC weighted change |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A | 4 | 116,569 | 228,467 | 1.96× | ≤2.00× | 2.33× | +5.9% | +6.2% |
| B | 4 | 107,358 | 229,421 | 2.14× | ≤0.80× | 3.03× | −0.2% | +6.2% |
| C | 4 | 92,643 | 436,021 | 4.71× | ≤0.60× | 4.27× | +29.9% | −15.8% |
| B+C | 4 | 200,000 | 665,442 | 3.33× | ≤0.75× | 3.58× | +17.7% | −6.6% |

## Where the cost went

Mean per B+C success. Opening misses count uncached input on each invocation's first step. Seconds include model calls and tool use, excluding external grading and controller transitions.

| Arm | Steps | Opening misses | Cached input | Uncached input | Output | Weighted credits | Seconds |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Historical ARC | 32.75 | 49,669 | 494,747 | 63,804 | 7,017 | 24.73 | 247.6 |
| Integrated ARC | 34.50 | 35,106 | 609,049 | 49,249 | 7,144 | 23.08 | 256.0 |
| Historical CLI | 15.50 | 12,884 | 206,600 | 17,868 | 2,870 | 8.51 | 108.0 |
| Contemporary CLI | 13.75 | 4,937 | 187,684 | 9,673 | 2,643 | 6.45 | 98.5 |

- ARC C opening misses fell from 27,474 to 11,120. Processing more cached history increased raw consumption. Standalone B+C weighted cost also fell, by 24.2%.
- Matched B+C used 795,586 Mastermind tokens across 47 steps and 1,866,180 worker tokens across 91 steps. Workers alone consumed 2.33× the entire CLI cost. Focus the next investigation on overlapping repository inspection and local measurement work, and the cost of carrying a long conversation into C.
- Across all 12 submitted ARC jobs the bridge logged 19 discovery calls, ten briefing updates, four batches, five overlap checks including one rejected request, and three finding writes. Calls and model steps are different units.
- Conservative review of the eight matched B+C planning decisions identified two standalone schema lookups for briefing updates as administration. That is 0.25 steps, 3,292 tokens and 0.054 weighted credits per decision. The corresponding four A decisions averaged 0.50 steps, 6,540 tokens and 0.121 credits. These are lower bounds. Investigative planner commands count as evidence and settled tool-free final choices as judgement. Ambiguous calls, combined actions and worker steps without sufficient evidence stay mixed. Mixed steps accounted for 57.0% of B+C planner spend. This cannot establish that all briefing or discovery calls were avoidable.

## Quality

Median throughput in millions of operations per second includes construction. Peak memory is the maximum observed candidate RSS in KiB. Both arms met every matched first-submission threshold. The additional ARC effort produced no consistent throughput advantage.

| Task | Read throughput CLI / ARC | Mixed throughput CLI / ARC | Peak KiB CLI / ARC | Mean seconds CLI / ARC |
| --- | ---: | ---: | ---: | ---: |
| A | 15.83 / 15.76 | — | 38,444 / 39,304 | 51.5 / 118.5 |
| B | 2.10 / 2.11 | — | 246,932 / 246,572 | 54.6 / 106.6 |
| C | 2.08 / 2.05 | 0.324 / 0.316 | 247,216 / 246,876 | 44.0 / 149.4 |

## Execution and accounting

The local integration included upstream main at 79f8bb3. One setup planner on f38e459 requested human-readable constraints as installation entries. ARC rejected the decision before worker admission. Revision 93c6665 constrained installation selectors and clarified instructions. A fresh seed replaced the setup seed. All matched trials used the same corrected code. No production deployment or real campaign was changed.

The local mounted controller adapter used Python 3.12.11, PostgreSQL 16.2, disposable Git, Codex 0.180.0 and GPT-6.3 Astra at medium effort and standard speed. ARC used App Server and its controller tools. Standalone used Codex CLI and resumed B for C. Both used the same subscription, fixture and objectives, without parallel inference, chat, plugins, browsing or user rules. Pair order was 24, 21, 22, 23. ARC started A on even IDs, reversing order for B→C. The unchanged Linux grader ran on CPU 6 with five repetitions and a 256 MiB limit in network-isolated Python 3.11.18 image 8ff0dad0288770cf81e040e10a2bfbad81a88cff439578603fa0810fe47ca8d2. The broken A control failed. Dictionary B and C controls both passed on this Python 3.11 image.

Supported by [sanitised receipts](results.json) and [the full comparison](comparison.json). Reproduce from the repository root with `python3.12 -m runner.efficiency.comparison < runner/efficiency/integrated/results.json`. Private histories, prompts, sources and account details are excluded.

- Matched spend was 4,841,910 tokens. Setup used 91,900. No unpaired spend. The budget guard paused before standalone B+C on pair 23. After authorisation to raise the ceiling, those two turns consumed 171,921 tokens with the same seed and settings. No earlier arm was repeated.
- Total spend was 4,933,810 of 5,200,000. All 37 invocations have receipts. No work remains in flight. The shared weekly indicator moved from 15% to 16% during the run. Rounding, shared activity and inconsistent reset timestamps prevent attributing that movement to this benchmark.
