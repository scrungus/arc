# ARC and standalone Codex comparison

This operator benchmark measures how much work each system does to deliver an independently graded result. It uses synthetic data and ordinary Python. It does not change campaign budgets or contact a provider. Run the commands below from ARC’s root with Python 3.11 or newer. For grading, use Linux with rootless Podman and a local Python image pinned by ID. Pin one available CPU and run one grade at a time.

## Reproduce a trial

Prepare two separate disposable working directories from the same revision. Supply only the generated files and printed objective to each arm. Keep this benchmark, grader, signed receipts, hidden seed and control solutions outside both working directories.

```sh
work=$(mktemp -d)
python3 -m runner.efficiency.trial prepare A "$work/a"
python3 -m runner.efficiency.trial prepare B "$work/b"
```

A starts with the duplicate-key defect. B starts from the correct sorted implementation. For a baseline check, submit A unchanged and confirm it fails. For a positive control replace the B index with the bundled control in an isolated rehearsal before issuing fresh directories to the agents.

```sh
python3 -c 'from runner.efficiency.workloads import CONTROL; print(CONTROL)' > "$work/b/index.py"
```

Set IMAGE to the local grading image ID, CPU to the chosen logical core and SEED to an integer. Grade only the submitted index. Use the identical parameters within a pair. For an actual trial, run the public tests in each agent sandbox as well and reject edits outside index.py. The grading command mounts only that source file in a read-only directory. It runs without a network, with dropped capabilities and a 256 MiB memory limit. The evaluator and implementation share a Python process inside that container. This is a synthetic experiment for reviewed code and is unsuitable for hostile submissions.

```sh
python3 -m runner.efficiency.trial grade A "$work/a" --image "$IMAGE" --cpu "$CPU" --seed "$SEED" > "$work/a.json"
python3 -m runner.efficiency.trial grade B "$work/b" --image "$IMAGE" --cpu "$CPU" --seed "$SEED" > "$work/b.json"
python3 -m runner.efficiency.trial prepare C "$work/b" --prior "$work/b.json"
```

Continue in the same workspace for C. Preserve each arm’s own B solution and history. After submitting C, grade it against the sorted-list mutation reference and the matching B result.

```sh
python3 -m runner.efficiency.trial grade C "$work/b" --prior "$work/b.json" --image "$IMAGE" --cpu "$CPU" --seed "$SEED" > "$work/c.json"
```

Each output includes a source digest, reference and candidate measurements, and the result. A failed quality check is a recorded outcome. Treat a missing measurement, unavailable container or infrastructure error as an incomplete trial. Resolve its cause before continuing.

## What counts as a pass

- A checks 10,000 generated cases against first-match semantics. Median CPU time including construction must be within 5% of the correct reference or faster.
- B uses one million records per workload and 100,000 operations for each of uniform queries, misses, repeated keys and skewed queries. It must achieve at least 1.30 times the aggregate reference throughput with no workload below 90% of reference.
- C adds 10,000 mutation checks and three mixed workloads of 12,000 operations each. Read, put and delete shares are 95/4/1, 60/25/15 and 30/40/30. Require at least 1.30 times the mixed reference throughput and 90% of the arm’s own verified B read throughput.
- Each timed sample includes index construction and operations. Compare summed median CPU nanoseconds over equal work using five repetitions per workload. Compare all answer digests with the reference and check the original data for mutations. Peak resident memory includes generated inputs. Treat small differences near a threshold as uncertain and repeat both arms.

## Metering

Use one raw delta per completed invocation, including failures. For a resumed CLI thread verify thread identity and subtract its previous cumulative receipt using `metrics.delta`. Missing or inconsistent receipts need reconciliation. Never infer a zero cost. Use separate groups for different models, speeds and rate schedules. Weights are a comparison proxy. Whole percentage point readings from a shared weekly allowance rarely resolve individual turns.

Each row for `python3 -m runner.efficiency.report` has a pair number, arm, stage, pass status and usage records with unique invocation keys. Pass a JSON object containing a trials array and a rates array ordered by uncached input, cached input and output per million. B failures count against B+C. Report C alone only for successful B runs. Never include account identities, raw model output or authentication data in a shared report.

Run `PYTHONPATH=tests python3 -m unittest test_efficiency` for the offline checks.

## Sensitivity and first-submission results

The primary workload spaces adjacent integer keys three units apart. To test sensitivity to key density, regrade saved B and C candidates with `--stride 1009` for both grades. This preserves the randomized operations, misses and number of records. Use the sparse B timing for C retention. Keep this secondary analysis separate from the original verdict. A failed sparse B cannot qualify a new C, even if the saved C can be timed independently.

See [first-submission results](RESULTS.md) for the experiment design, limitations and interpretation. Recompute arm totals from the redacted data without calling a provider.

```sh
python3 -m runner.efficiency.report <runner/efficiency/results.json
```

Each row includes the seed, candidate SHA-256, quality checks, summed median CPU nanoseconds and per-invocation metering. A model step is a distinct increase in reported cumulative input within that invocation. Opening context counts are the first step's input and cached input, already included in the receipt. The `calls` field counts completed MCP calls. Inference seconds include CLI startup and tool execution, excluding external grading and campaign transitions. For a resumed thread, subtract the prior cumulative counters once before writing the row.

## Compare the integrated series

See the [implementation and offline checks](IMPLEMENTATION.md) before a live run. Keep historical results immutable. The following command reads a new local file and performs no inference.

```sh
python3 -m runner.efficiency.comparison < "$work/current.json"
```

Use the historical row layout with current rates, plus separate `setup` and `unpaired` arrays of invocation receipts. Use an empty array when a category has no spend. Keep seeds and grade digests private during execution. Use `comparison.admission` with all prior receipts from the series, its authorised starting allowance, the proposed reservation and positive headroom before issuing more work. An unresolved invocation requires reconciliation.

For ARC, `comparison.invocation` projects a trusted receipt and the matching controller disposition into a sanitised usage row. Supply a unique pseudonymous key. Keep the full ledger and raw traces outside the report. Include each model step's usage delta and action names. Verify the classification sample against observable actions privately. A reviewed step can carry `reviewed` equal to `administration`, `evidence`, `judgement` or `mixed`. A capacity call alone does not prove the information was redundant. Without enough evidence the step stays mixed. A committed decision counts once regardless of bundle size.

The report compares both periods at the original rates and shows the new series at current rates separately. It separates unpaired spend, including unfinished B sequences, and leaves ratios undefined where no verified result exists. For the common denominator use the independently graded outcome. Report attributable weekly use only when uncontaminated observations with a common reset exist.
