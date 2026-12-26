# ARC 0018 integrated benchmark · 26 December 2026

**Incomplete series.** Four matched A trials and three matched B→C sequences. All 20 matched submissions passed. ARC also passed the fourth B and C. The remaining 238,111 tokens are below the largest observed standalone B→C cost of 257,494. Standalone B and C for pair 23 were not started.

ARC reused both eligible histories on all four follow-ups. On the three matched sequences it used 2.94× as many raw tokens and 3.31× the weighted credits of contemporary standalone Codex. The [historical comparison](../RESULTS.md) was 2.49× and 2.91× respectively. Different samples, timing variation and the missing pair limit the comparison. These results do not isolate any one change.

## Cost per verified success

Means include all invocations in each matched trial. B+C counts each sequence once. Tokens include cached input. Weighted figures are estimates using the same standard-speed weights in both periods. The [OpenAI rate card](https://help.openai.com/en/articles/12642688-chatgpt-rate-card-for-plus-pro-and-business) listed 200, 10 and 1,000 credits per million uncached input, cached input and output tokens respectively.

| Task | Pairs | CLI tokens | ARC tokens | Raw ratio | Target | Weighted ratio | ARC raw change vs historical | ARC weighted change |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A | 4 | 116,569 | 228,467 | 1.96× | ≤2.00× | 2.33× | +5.9% | +6.2% |
| B | 3 | 113,245 | 257,288 | 2.27× | ≤0.80× | 3.12× | +11.9% | +13.3% |
| C | 3 | 96,115 | 358,614 | 3.73× | ≤0.60× | 3.56× | +6.8% | −26.8% |
| B+C | 3 | 209,360 | 615,902 | 2.94× | ≤0.75× | 3.31× | +8.9% | −10.2% |

## Where the cost went

Mean per B+C success. Opening misses count uncached input on each invocation's first step. Seconds include model calls and tool use, excluding external grading and controller transitions.

| Arm | Steps | Opening misses | Cached input | Uncached input | Output | Weighted credits | Seconds |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Historical ARC | 32.75 | 49,669 | 494,747 | 63,804 | 7,017 | 24.73 | 247.6 |
| Integrated ARC | 33.00 | 35,244 | 560,060 | 49,047 | 6,796 | 22.21 | 234.1 |
| Historical CLI | 15.50 | 12,884 | 206,600 | 17,868 | 2,870 | 8.51 | 108.0 |
| Contemporary CLI | 14.33 | 4,931 | 196,741 | 9,855 | 2,764 | 6.70 | 102.2 |

- ARC C opening misses fell from 27,474 to 11,202. Processing more cached history increased raw consumption. Standalone B+C weighted cost also fell, by 21.2%.
- Matched B+C used 642,119 Mastermind tokens across 38 steps and 1,205,588 worker tokens across 61 steps. Workers alone consumed 1.92× the entire CLI cost. Focus the next investigation on overlapping repository inspection and local measurement work, and the cost of carrying a long conversation into C.
- Across all 12 submitted ARC jobs the bridge logged 19 discovery calls, ten briefing updates, four batches, five overlap checks including one rejected request, and three finding writes. Calls and model steps are different units.
- Conservative review of the six matched B+C planning decisions identified two standalone schema lookups for briefing updates as administration. That is 0.33 steps, 4,390 tokens and 0.073 weighted credits per decision. The corresponding four A decisions averaged 0.50 steps, 6,540 tokens and 0.121 credits. These are lower bounds. Investigative planner commands count as evidence and settled tool-free final choices as judgement. Ambiguous calls, combined actions and worker steps without sufficient evidence stay mixed. Mixed steps accounted for 58.6% of B+C planner spend. This cannot establish that all briefing or discovery calls were avoidable.

## Quality

Median throughput in millions of operations per second includes construction. Peak memory is the maximum observed candidate RSS in KiB. Both arms met every matched first-submission threshold. The additional ARC effort produced no consistent throughput advantage.

| Task | Read throughput CLI / ARC | Mixed throughput CLI / ARC | Peak KiB CLI / ARC | Mean seconds CLI / ARC |
| --- | ---: | ---: | ---: | ---: |
| A | 15.83 / 15.76 | — | 38,444 / 39,304 | 51.5 / 118.5 |
| B | 2.11 / 2.06 | — | 246,932 / 246,572 | 56.9 / 116.0 |
| C | 2.07 / 2.01 | 0.323 / 0.307 | 246,472 / 246,724 | 45.4 / 118.0 |

## Execution and accounting

The local integration included upstream main at 79f8bb3. One setup planner on f38e459 requested human-readable constraints as installation entries. ARC rejected the decision before worker admission. Revision 93c6665 constrained installation selectors and clarified instructions. A fresh seed replaced the setup seed. All matched trials used the same corrected code. No production deployment or real campaign was changed.

The local mounted controller adapter used Python 3.12.11, PostgreSQL 16.2, disposable Git, Codex 0.180.0 and GPT-6.3 Astra at medium effort and standard speed. ARC used App Server and its controller tools. Standalone used Codex CLI and resumed B for C. Both used the same subscription, fixture and objectives, without parallel inference, chat, plugins, browsing or user rules. Pair order was 24, 21, 22, 23. ARC started A on even IDs, reversing order for B→C. The unchanged Linux grader ran on CPU 6 with five repetitions and a 256 MiB limit in network-isolated Python 3.11.18 image 8ff0dad0288770cf81e040e10a2bfbad81a88cff439578603fa0810fe47ca8d2. The broken A control failed. Dictionary B and C controls both passed on this Python 3.11 image.

Supported by [sanitised receipts](results.json) and [the full comparison](comparison.json). Reproduce from the repository root with `python3.12 -m runner.efficiency.comparison < runner/efficiency/integrated/results.json`. Private histories, prompts, sources and account details are excluded.

- Matched spend was 3,855,930 tokens. Setup used 91,900. Unmatched ARC B+C used 814,059 including a 552,545-token final worker. Including that fourth ARC sequence would bring its four-sequence mean to 665,442 tokens.
- Total spend was 4,761,889 of 5,000,000. All 35 invocations have receipts. No work remains in flight. The shared weekly indicator moved from 15% to 16% during the run. Rounding, shared activity and inconsistent reset timestamps prevent attributing that movement to this benchmark.
