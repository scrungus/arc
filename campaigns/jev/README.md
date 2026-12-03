# Exact relation cache pilot

This first campaign asks whether a stored decision can be reused without changing the result. The synthetic scorer asks whether the right-hand string starts with the left-hand string. This gives the operator inexpensive, directional ground truth. It measures cache correctness only.

On Linux with Python 3.11+, SQLite, util-linux and working unprivileged bubblewrap namespaces, run from the repository root with a private ARC home outside the checkout:

```sh
./arc --home "$ARC_HOME" setup jev-cpu --jobs 1 --brief "$PRIVATE_BRIEF"
./arc --home "$ARC_HOME" job "Check exact relation reuse across a reopen and version changes" jev-cpu exact-cache@1
python3 campaigns/jev/replay.py "$ARC_HOME/lab.sqlite" "$EVIDENCE_SHA256"
```

The private database stores the brief, manifest, hashes of candidate, supervisor and oracle, raw trace, and portable sample cache. Replay verifies the evidence against those checked-out revisions. A SQLite transaction serializes same-key misses. A fresh candidate process handles every request, including restart after a failed score. The supervisor owns the uncached answer and counts scorer requests independently. This evaluator is for trusted, fixed source. Its fixtures and oracle are visible in the read-only package. A production engine, private holdout, semantic model accuracy, and warming policies remain future work.

## First GPU comparison

Use TinyBERT as the conventional cross-encoder control, with raw relevance logits for ordered query/document pairs. The checkpoint is Apache-2.0, the inference backend is MIT-licensed tinygrad v0.12.0, and the SciFact dataset card specifies CC BY-NC 2.0. Keep artifacts local and respect the dataset's attribution and noncommercial terms. [Model](https://huggingface.co/cross-encoder/ms-marco-TinyBERT-L2-v2/tree/81d1926f67cb8eee2c2be17ca9f793c7c3bd20cc) · [Backend](https://github.com/tinygrad/tinygrad/tree/6b0a9f5ee6890facbbe3674fed8002fac2fa918c) · [SciFact](https://huggingface.co/datasets/allenai/scifact/tree/1fe54665deee011033b2dd98db5752e0d586fdfb) · [BEIR corpus](https://huggingface.co/datasets/BeIR/scifact/tree/b3b5335604bf5ee3c4447671af975ea25143d4f5) · [Development labels](https://huggingface.co/datasets/BeIR/scifact-qrels/tree/2938d17dc3b09882fdb8c12bbbe2e2dc0e75a029)

The preparation script checks upstream Git/LFS identities before scoring eight development pairs with ONNX Runtime on CPU. Each pair uses at most 64 tokens. Full token counts remain in the reference file. The worker sees token IDs and weights only. All samples are judged positives, so this sweep cannot estimate retrieval accuracy. It does not cache a clipped input as a full-document judgment. Ollaya and grouped decision questions are deferred.

On the approved GPU host, create a private artifact directory and Python environment outside Git. The tested preparation used DuckDB 2.0.1, tokenizers 0.23.3, NumPy 2.5.5 and ONNX Runtime 1.32.0. From that directory run the checked-out `gpu/prepare.py`, clone the pinned tinygrad revision above to `backend/`, and retain the package versions. Model and corpus artifacts must never be committed.

```sh
./arc --home "$ARC_HOME" setup jev-4070 --jobs 1 --artifacts "$ARTIFACTS"
./arc --home "$ARC_HOME" job "Compare fixed SciFact development pair logits across batch sizes" jev-4070 scifact-logits@1
```

The GPU profile requires the completed CPU gate. It uses a rootless non-networked container, the shared ARC GPU lock, a 240-second workload deadline and a 2 GiB host memory limit. It stops under observed VRAM pressure. This lease covers ARC workers only. CPU reference scores stay outside the worker image. Every batch must agree with the independent CPU logits to absolute tolerance 0.002. The sweep retains first-run timings separately from repetitions and records individual batch-one latencies. Eight development pairs do not support tail-latency or saturation claims. Local images include matched vendor driver components and must stay private.

A failed attempt is charged and retained. After explicit fresh authorization, an operator can approve one replacement using `setup jev-4070 --jobs 1 --artifacts "$ARTIFACTS" --retry-failed "$FAILED_EVIDENCE_SHA256"`. The replacement manifest links the original failure and approval.

### Feasibility result

A bounded RTX 4070 run compared 72 GPU logits (eight pairs × three batch sizes × three repetitions) with independent ONNX Runtime CPU logits on the identical token IDs. Maximum absolute error was 0.00000620 against the predeclared 0.002 gate. All eight pairs exceeded the 64-token limit. These results apply to their clipped representations only.

At concurrency one, median warm singleton latency was 72.0 ms over 16 requests. Warm throughput was 13.9, 38.4 and 88.3 pairs/s for batches 1, 4 and 8 respectively, calculated from two eight-pair passes per batch size. These are worker timings including score readback. The first batch-one pass took 48.36 s; the total container run took 54.48 s. The first attempt failed on image permissions before inference and remains recorded separately. No ranking or full-context quality metric was measured.

For a typed decision comparison, Ollaya's pinned Decima-small registry manifest identifies 510,020,643 bytes of model layers and an Apache-2.0 checkpoint. A separate local Ollaya runner and same-endpoint reference are needed. Start with short complete inputs, reject overlength responses, and compare singleton and grouped decisions before allowing reuse across request shapes. [Runtime and layer digests](https://github.com/ollaya-dev/ollaya/blob/8f400d45c5ee9bcf55a628b21993d3022ab34b89/registry/v2/library/decima/manifests/small) · [Model and license](https://huggingface.co/amyrmahdy/decima-small/tree/2e7f4d0757df0215f48f2a9b2b589e1f3a6348ed)

### Typed-decision CPU pilot

The `jev-typed-cpu` profile runs the verified Apache-2.0 [Ollaya v0.18.0 release](https://github.com/ollaya-dev/ollaya/releases/tag/v0.18.0) and the pinned Decima-small manifest above. The release and registry snapshot have identical model manifest bytes. Stage the archive and checked model layers outside Git with `python3 campaigns/jev/typed/prepare.py "$ARTIFACTS"`. From the checkout:

```sh
./arc --home "$ARC_HOME" setup jev-typed-cpu --jobs 1 --artifacts "$ARTIFACTS"
./arc --home "$ARC_HOME" job "Compare ordered containment decisions on complete synthetic states" jev-typed-cpu decima-decisions@1
```

Every decision uses the same local `/api/decide` endpoint. A blue box contains a coin and a pen sits outside. The model chose “yes” for all three containment questions: box → coin, coin → box, and box → pen. It matched one of the three independent relation labels and all three color controls. All six short decisions matched their grouped counterparts exactly at the returned probability precision. Two concurrent singleton repeats also matched. This tiny fixture exposes a directional failure and does not justify cache reuse across question groupings in general.

The overlength control returned HTTP 200 with truncation flagged, and the malformed question returned HTTP 422. Both were ineligible for exact-cache insertion. The runner retains raw evidence only. Ollaya reported CPU execution and zero VRAM, and its private loopback daemon exited after the trial. The registered typed profile explicitly selects CPU and supplies a private device tree.


### CUDA packaging check and next experiment

A separate one-request hardware check used the same release binary and existing model manifest, with the campaign-local CUDA 13 pack, compute devices and explicit `cuda:0` selection. Both the release archive digest and the per-library checksums passed. The untruncated request returned HTTP 200. The runtime reported Decima-small F32, `cuda:0`, and 510,021,184 bytes of model VRAM. The daemon exited and device memory returned to its pre-probe level. This establishes CUDA feasibility for that build. It is a single cold request and supplies no throughput or quality estimate. [Ollaya v0.18.0 distribution layout](https://github.com/ollaya-dev/ollaya/blob/v0.18.0/docs/distribution.md)

**Next ticket — test role sensitivity before optimizing serving.** Freeze one prompt and the exact input framing. Build a development fixture from 12 new asymmetric facts across containment, precedence, and ownership. For each fact score the stated orientation, its reversal, and an unrelated negative. Report all three predictions per fact, false-positive rate, and always-yes/always-no controls. Reserve a separate sealed set of entities, phrasings and facts for later confirmation. Use the previous three cases only as recorded diagnostic evidence and score the holdout once after freezing the protocol.

### Registered directional development result

The fixed `jev-gpu` profile uses the same verified Ollaya v0.18.0 archive, Decima-small manifest and CUDA 13 pack. Place the release's verified `ollaya-linux-amd64-cuda.tar.zst` at `$ARTIFACTS/cuda-check/pack.tar.zst` alongside the typed profile artifacts. An operator authorizes one job with `./arc --home "$ARC_HOME" setup jev-gpu --jobs 1 --artifacts "$ARTIFACTS"`. Submit with:

```sh
./arc --home "$ARC_HOME" job "Evaluate directional relations on the frozen development triples" jev-gpu direction@1
```

Commit `48fb4ea` froze the 12 development facts, role framing, gold labels and gate before inference. Passing required at least 28/36 correct decisions and 8/12 entirely correct triples. Decima-small answered yes on all 36 requests: 12/12 correct as stated, 0/12 reversed, 0/12 unrelated negatives and 0/12 complete triples. Always-yes scored 12/36 and always-no scored 24/36. All 36 responses explicitly reported complete input (112–117 tokens; 512-token context). The evaluator checked the loaded model digest, CUDA device and positive VRAM allocation. The namespace and daemon were torn down. A separate confirmation fixture was reserved before dispatch and never run. This is a negative development result for the frozen prompt, model and synthetic facts; it does not estimate task-wide accuracy.

### Winnow E4B comparison

The registered `jev-winnow-gpu` environment evaluates the same 36 development inputs and choice prompt with Winnow E4B Q8_0. The operator supplies the Ollaya v0.18.0 runtime archive, CUDA pack and a model store containing the verified [E4B manifest](https://github.com/ollaya-dev/ollaya/blob/v0.18.0/registry/v2/library/winnow/manifests/e4b) and its five digest-addressed blobs. The upstream model release includes its Apache 2.0 license and base-model attribution. [Pinned weights and release files](https://huggingface.co/EldanRing/Winnow-E4B/tree/734302fe5fbfeb3f21a7ece62653c9539be4aaf3)

```sh
./arc --home "$ARC_HOME" setup jev-winnow-gpu --jobs 1 --artifacts "$ARTIFACTS"
./arc --home "$ARC_HOME" job "Evaluate directional relations on the frozen development triples" jev-winnow-gpu winnow-direction@1
```

Winnow passed the preregistered development thresholds with 35/36 correct decisions and 11/12 complete triples. Correct by orientation was 12/12 stated, 11/12 reversed and 12/12 unrelated. The corresponding Decima-small run scored 12/36 and 0/12 complete triples. Each stated yes score exceeded both controls for its fact. Median paired margins were +74.115 percentage points against reversed and +83.080 against unrelated. All 36 Winnow responses reported complete input (128–133 tokens).

The RTX 4070 run reported 1.737 seconds of load time and 39.34 ms median singleton backend evaluation time (39.07–66.50 ms). These endpoint counters exclude acquisition. Three one-second device samples reached 5,983 MiB used and 93% utilization. Sampling can miss short peaks. The daemon exited and device usage returned to 1 MiB at 0% utilization. Private evidence SHA-256: `c53bca1346c6afa83179e1c24ed51da29ced50d87da49dc9399297f5d4d18d21`. This fixture supports a frozen confirmation experiment. It gives no estimate of retrieval quality or cache speedup.

### Laya English comparison

Use `jev-laya-gpu` with `laya-direction@1` in the setup and job commands above. Supply the original English `laya:en` manifest and its digest-addressed layers in the same artifact layout. ARC verifies the weights, ONNX graphs and remaining layers, then checks for the English model identity, CUDA device, F16 precision and complete input. The 421M-parameter release carries the Apache 2.0 license. [Pinned registry manifest](https://github.com/ollaya-dev/ollaya/blob/v0.18.0/registry/v2/library/laya/manifests/en) · [Pinned model release](https://huggingface.co/convaiinnovations/laya/tree/aa8c91ca088ec597df95a0d1c76b3063cb2ae5e8)

On the frozen development fixture Laya scored 19/36 with 3/12 complete triples, below both gates. It correctly classified 10/12 stated, 5/12 reversed and 4/12 unrelated cases. Stated yes scores beat reversed scores 11 times and lost once (median paired margin +23.39 percentage points). Against unrelated scores the record was 10 wins and two losses (median +12.375 points). All 36 inputs were complete at 57–60 tokens. Backend load took 1.344 seconds; across the 35 singleton requests after the first, median backend evaluation was 4.517 ms and median server total was 4.568 ms. A single one-second GPU sample showed 163 MiB used, too sparse to establish peak VRAM. The daemon exited and usage returned to 1 MiB. Private evidence SHA-256: `97136fc96a90201e375ec26fe4f07d8a1306b7790115c8ee119cadaa080d1a68`.

### Exact-cache latency protocol

Before dispatch, register 96 chronological two-candidate queries per scenario. In the overlap trace three hot candidate pairs recur; every fourth query retains one hot item and introduces a new one. The control has 192 distinct candidates. Run both arms per query, alternating which goes first, serial singleton API calls and identical order. One disjoint warm-up excludes model loading. Each scenario starts with an empty private filesystem-backed SQLite store; direct scoring has no result store. Cache the full typed answer after a complete validated decision, keyed by effective state, question, pinned manifest and schema. Require exact ordered answer parity, including scores, and expected inference counts. Measure query wall time from candidate construction through decoding and any SQLite commit, before evidence recording. Report median, nearest-rank p95, zero-miss queries, pair hits, calls and per-hit thread CPU (key through result decode). The client and daemon share a private loopback namespace. These are single-run local measurements on shared hardware, without batching, quality evaluation or speculative warming.

The protocol at commit `2322fba` ran once through `./arc --home "$ARC_HOME" job "Measure paired exact-cache query latency" jev-cache-gpu cache-latency@1` after one-job setup using Winnow's artifacts. All ordered answers and probabilities matched on all 192 paired queries. The excluded cold load took 1.878 s. Median direct backend inference was 39.60 ms per candidate.

| Trace | Arm | Query p50 / p95 (ms) | Inferences | Pair hits | Zero-miss queries |
|---|---|---:|---:|---:|---:|
| Overlap | Direct | 79.981 / 82.648 | 192 | 0/192 | 0/96 |
| Overlap | Exact cache | 0.076 / 42.792 | 30 | 162/192 | 69/96 |
| Unique | Direct | 79.903 / 82.632 | 192 | 0/192 | 0/96 |
| Unique | Exact cache | 80.168 / 82.386 | 192 | 0/192 | 0/96 |

An overlap hit used a mean 30.77 microseconds of client thread CPU. With zero reuse, caching saved no inference and added 0.265 ms to the observed median. The small no-reuse p95 difference has no established significance. These measurements apply to this file-backed SQLite pilot, synthetic trace and serial local client. They exclude remote network latency, batching and production storage behavior. Private evidence SHA-256: `c0a465729f83b8bd8d989b76d046f9a62457165118e4f530693b211e8efe84be`.

### Bounded planner-led continuation

With the privately staged original brief, verified SciFact and Winnow artifacts, the prepared Python environment (DuckDB 2.0.1), and the isolated subscription planner already signed in, run from the reviewed checkout:

```sh
timeout 1200 "$PILOT/prep-env/bin/python" -B -m campaigns.jev.commission "$PILOT" "$PILOT/commission-tranche-1"
```

The operator owns the private state directory and supplies the pinned Codex binary on PATH. Reusing a completed directory returns its report. An incomplete ledger blocks further dispatch pending reconciliation. The private ledger holds the original brief digest, the filtered commission, decisions, input digests, provider receipts and experiment evidence. The fixed menu allows one lexical development baseline, one structural CPU comparison and three CUDA trace variants. The planner may also stop and describe unavailable work. Each call receives the open scientific commission, fixed capabilities, prior findings and the results so far. Use a new state directory only for a separately authorized tranche.

The first live tranche took two planner calls and 52.5 seconds. ARC first selected BM25 coverage because candidate pruning had little evidence. Across 32 numerically ordered training queries and all 5,183 SciFact documents, macro recall of known relevant documents was 0.344, 0.625, 0.750, 0.875 and 0.875 at depths 1, 5, 10, 50 and 100. Incomplete labels and the deterministic training subset limit interpretation. ARC identified exhaustive Winnow development scoring as an unavailable capability needed to measure scorer-relative coverage. Its second decision chose the 5/96 miss-bearing trace at the nearest-rank p95 boundary. Pair results matched exactly, cache hits were 186/192 and 91/96 queries were all hits. Direct query p50/p95 measured 78.470/81.446 ms versus 0.070/19.590 ms cached. This is one synthetic serial trace. The tranche stopped at its two-call/two-experiment budget.

The registered exhaustive development scan uses six train-query IDs ordered by SHA-256 of a fixed versioned seed and ID. Per query it selects one hash-ordered known relevant document and 23 hash-ordered documents outside that query's positive qrels. Neither ranking participates in selection. Exhaustive refers to each 24-document pool. Both methods see the same complete query, title and abstract. Winnow uses the existing choice template with the fixed relation “is supported by” on every call. BM25 uses pool-local IDF; ties for both rankings break by ascending numeric document ID. Preregistered metrics are coverage of Winnow's top three and known-positive recall (all known positives and pool-only denominators) for BM25 depths 3/6/12/24. Incomplete qrels and deliberate positive enrichment limit interpretation. The bounded scan allows 144 serial calls, 240 seconds, with no retry or truncated decisions.

In the next tranche ARC selected that scan over the other registered options. Its second planner call interpreted the result and stopped. Counting the original failed GPU admission and CUDA packaging probe left one experiment in the original 12-attempt allowance. The private brief was unchanged. All 144 Winnow CUDA decisions reported full input. Across six pools, BM25 retained 8/18, 11/18, 16/18 and 18/18 of Winnow's top-three documents at depths 3, 6, 12 and 24. Every pool's selected known positive appeared in its BM25 top three. Macro recall against all known positives was 87.5% at all four depths because some known positives were outside the sampled pools. These labels are incomplete; disagreement with Winnow alone establishes no relevance gain. ARC nominated an independently judged fixed-corpus sweep with scorer-relative coverage and nDCG@10 as a follow-up. Private evidence SHA-256: `0c95d66537aae63ddfa0be3c6eaa19420adfa2b4e89ba3218752f29a9da64ca7`.

For replay, add `--continuation "$PILOT/commission-tranche-1/loop.db"` to the commission command and use the completed `commission-tranche-2` state directory. `--dry-scan` validates dataset digests and reports the design hash without inference. The previous trace's cached p95 was confirmed from its raw observations as rank 92 of 96, 19.589503 ms, using nearest rank.

The separately authorized December 3 continuation retains both predecessor reports, the private amended brief and the per-pool overlap analysis. Replay the completed ledger using the same commission entry point with state `"$PILOT/commission-dec3"`, `--continuation "$PILOT/commission-tranche-1/loop.db" --resume-dec3`. Four planner calls selected the shared-corpus sweep, composition count, eight-miss replay and stop, in that order. The three attempts and two GPU reservations (240 seconds each) were charged to the fresh tranche. Wall time was 109.41 seconds. Cumulative campaign accounting reached 15 attempts and eight live research planner calls.

On six new training queries sharing 24 documents enriched for all their known positives, observed binary-qrel nDCG@10 was 0.917 for BM25 and 1.000 after Winnow reranking at each tested depth. BM25 depths 3/6/12/24 covered 11/14/14/18 of the 18 exhaustive top-three positions. SciFact evidence judgments can include refutations, whereas the Winnow prompt specifically asks about support. Incomplete judgments and this small enriched corpus limit interpretation. On a constructed 96-query composition trace, structural counts were 24 pair computations versus 192 for a complete-query cache. On the measured eight-miss trace, direct and cached p95 were 81.896 ms and 19.770 ms with 192 and 9 inferences respectively. ARC proposed comparing budgeted warming with exact memoisation across a burst and workload shift, measuring foreground latency and total GPU cost. That proposed experiment has no result yet. Private final report SHA-256: `6e498541880739b510b386382f00f76780bed4f0558f21e0ff0e40942bd67252`.

### Campaign token budget

Use one private research base per campaign. Set its budget on the first
token-metered tranche. Later invocations using that base inherit the saved
limit, including when they use new state directories or omit the flag.

```sh
python -m campaigns.jev.commission "$PILOT" "$PILOT/tranche-a" --token-limit "$TOKEN_BUDGET"
python -m campaigns.jev.commission "$PILOT" "$PILOT/tranche-b" --continuation "$PILOT/tranche-a/loop.db"
```

Choose `TOKEN_BUDGET` before the first command. Zero disables planner starts.
The campaign stores its ID, limit, operation receipts and accepted report
hashes in `$PILOT/codex-campaign.sqlite3`. Keep this database with the
campaign. Each tranche keeps its own scientific record in its state
directory. A conflicting limit or a predecessor from another token-metered
campaign is rejected. The base allows one active commission writer. Metering
begins at enablement and leaves historical tranches and reports intact.

Each planner start checks known input plus output tokens. Cached input and
reasoning output are already included. A turn may overshoot before exec JSON
reports usage. An unresolved receipt blocks the next admission across the
campaign. This ledger measures ARC consumption independently of subscription
quotas. Reports show the campaign totals at tranche completion.

Token-metered runs can review existing evidence after the experiment slots
are spent. Experiment, GPU and wall-time safeguards still apply.
`--emergency-max-calls N` adds an optional per-tranche safety stop.
A campaign that has never enabled token metering retains its legacy call cap.

To begin token metering after the completed December 3 Jev tranche, use a
fresh state directory and its genuine final ledger as the predecessor:

```sh
python -m campaigns.jev.commission "$PILOT" "$PILOT/first-metered" \
  --continuation "$PILOT/commission-dec3/loop.db" --token-limit "$TOKEN_BUDGET"
```

This entry point verifies the pinned December start and final records and the
original brief, carries forward all three reports, and excludes their completed
experiments from the menu. The meter records where accounting began. Historical
tokens are excluded from its totals. Reopening the same completed state returns
its saved report. Continue subsequent tranches from the metered ledger.

### Model tiers for the commission and delegated artifacts

Pass `--role-config roles.json` to the existing commission command to select a model and reasoning effort for either role. Omitted roles retain the pinned CLI's existing defaults. Discover IDs and supported efforts on the runner with `codex debug models --bundled`. This reads the bundled catalog offline. Account access to a particular model is determined at invocation.

```json
{
  "mastermind": {"model": "gpt-6.2-astra", "effort": "high"},
  "worker": {"model": "gpt-6.2-sol", "effort": "low"}
}
```

The mastermind receives the research brief and chooses registered experiments. Deterministic experiments keep their existing evaluators and require no worker model. The operator can separately commission a worker to author a small ranking-key expression:

```sh
python -m campaigns.jev.commission "$PILOT" "$PILOT/rank-key-001" \
  --role-config roles.json --worker-task rank-key
```

Use a fresh worker state directory and the same research base as an existing token-metered campaign. Each worker request reserves one operation in that campaign before invoking the isolated CLI. The read-only worker receives a fixed synthetic specification. ARC parses its proposed sort key and checks a nine-row fixture including negative scores and ties. The completed entry in `worker.jsonl` contains the reusable expression. Failed validation still consumes reported tokens. An unresolved operation blocks further admissions under the existing meter. The limit governs admission; the final turn can exceed the remaining tokens.

The shared meter joins `codex_roles` to `codex_attempts` by operation ID to attribute the original token counters to each role. Null requested model or effort means the CLI selected the default. The exec receipt currently supplies no verified resolved model ID. Historical operations without role metadata keep their existing charges.

To let the mastermind delegate without another operator action, add `--enable-worker-task rank-key` to a normal token-metered commission invocation. Role configuration alone does not enable delegation. ARC offers this fixed task once per tranche, within the existing experiment limit. The worker reserves its own operation after the mastermind charge. The next mastermind turn receives the evaluator verdict, evaluator version, case count, operation ID and artifact digest. The expression stays in the private evidence and delegated worker journal. A failed or ambiguous invocation stops the tranche for reconciliation; replaying the same directory cannot launch it twice.

### Campaign token limit modes

The existing campaign meter defaults to `hard`. A new metered campaign can choose `--token-limit-mode soft` at initialization. On later launches this option asserts the saved mode. At a writer-idle boundary, select the mode using the same research base as the ongoing campaign:

```sh
python -m campaigns.jev.commission "$PILOT" "$PILOT" --set-token-limit-mode soft --token-limit 1000000
```

This standalone command acquires the commission's nonblocking exclusive base lock, checks the existing amount, appends a policy event and exits. The second positional path is unused. Its JSON receipt identifies the campaign, unchanged limit, known usage, unknown attempts and selected mode. A busy lock, active task, unknown usage or mismatched expected amount prevents the change. Use the same command with `hard` to switch back. Subsequent launches across state directories must use the policy-aware controller.

Counts arrive after Codex returns. Neither mode guarantees a literal mid-call cap. At or above the limit a fresh turn or task cannot start. Hard mode settles an admitted call and uses the local evaluator and report. In soft mode an experiment selected and admitted below the cap gets a durable task ID. If an admitted worker reaches the limit, its existing dispatch can finish verification. Only if the planner requested an interpretation with a reason before dispatch and the verified evidence is available may one closing mastermind call exceed the cap. Its input contains that task ID and verified result, its only accepted action is stop, and its actual usage is charged normally. Existing time and emergency call limits still apply. No extra worker, experiment or subsequent continuation is authorized. An interrupted or ambiguous reservation is never automatically retried.

For an implementation task, pass `--worker-only --enable-worker-task shortlist-patch` to
`python -m campaigns.jev.commission` with your metered campaign and role config.
The mastermind may select a separate worker session to edit one registered SQL
file. The worker receives its pinned source in the packet and returns a scoped
replacement. The controller materializes it in a disposable directory and saves
`candidate.patch` in the tranche. An independent read-only SQLite fixture tests
six budgets. The next mastermind turn receives the verdict and hashes. Neither
role needs a checkout mount or a shell. Existing fixed benchmarks still execute
deterministically. The homelab operator session is outside this loop.

### Product worker pilot

`jev-cli-arity` offers a fixed engineering task against standalone Jev Engine revision
`6f940196f8ac5a14dbe9046d19c414fcd7ba6d51`. The mastermind selects the task
and supplies its predicted outcome. A separate worker receives the real
`src/main.rs` and proposes a structured Rust guard. The deterministic controller
applies that edit to the pinned Git archive. No model receives a mount or shell.
The independent controller builds and tests both revisions in separate offline
containers and checks CLI behavior for zero, one and two database arguments.
Only the one-file diff, receipts and evaluator provenance are retained in the
private tranche. Applying the candidate to the product requires separate review.

At a coordinated idle boundary, with the existing budget and role config:

```sh
export ARC_JEV_PRODUCT_REPO=/path/to/operator-owned/jev-engine
export ARC_JEV_VENDOR=/path/to/verified/jev-engine-build-vendor
export ARC_JEV_CONTAINER=podman
python -m campaigns.jev.commission "$CAMPAIGN" "$FRESH_TRANCHE" \
  --continuation "$PREDECESSOR/loop.db" --role-config "$ROLES" --enable-worker-task jev-cli-arity --worker-only \
  --emergency-max-calls 2
```

Allow for two mastermind calls and one worker against the shared token meter.
Use the existing predecessor/continuation arguments when continuing a metered
tranche. Prestage the pinned Rust image. Build the locked vendor tree once with
`python -m campaigns.jev.prepare_product_vendor "$ARC_JEV_VENDOR"` using a new destination
and the pinned product checkout. The evaluator verifies its complete digest (see
`product_worker.py`); evaluation uses a read-only, nonroot container with no
network, host mounts or runtime socket and 2 CPUs, 2 GiB memory and a
180-second deadline per build. The controller needs access to the operator's
container runtime. The offline transport test uses `ARC_RUN_PRODUCT_FIXTURE=1`
with the same three environment variables and the pinned CLI on PATH.

A settled product artifact that fails the registered Rust admission or acceptance
gate ends its tranche as `worker artifact rejected`. The audit links the task
ID, worker operation, output and journal digests. Failed work has no promoted
evidence or interpretation allowance. Unknown usage still blocks admission.
For the legacy `metered-42-worker` validation failure only, use
`python -m campaigns.jev.recover_worker "$CAMPAIGN" --journal-sha256 "$VERIFIED_DIGEST"`.
The command verifies both locks, runner termination, journal, task linkage and
settled receipts. Replaying the same recovery makes no provider call.

### Mixed research and implementation

At the next approved tranche boundary, the same commission command can offer
deterministic experiments and individually named product jobs together:

```sh
python -m campaigns.jev.commission "$CAMPAIGN" "$FRESH_TRANCHE" \
  --continuation "$PREDECESSOR/loop.db" --role-config "$ROLES" \
  --worker-catalog campaigns/jev/worker-catalog.json \
  --worker-catalog-sha256 3ca807a02350ec10bd82398801376045251c8cd785b7bfe2d2e44dfd4b18f3b0 \
  --emergency-max-calls 2
```

Use the existing product checkout, verified vendor tree and pinned Rust image
described above. The exemplar catalog offers CLI argument validation and two
document-field validation tasks. The mastermind can also select an existing
deterministic experiment, review, or stop. The normal continuation allows one
trial; the catalog grants no additional allowance. The planner and any selected
worker share the existing campaign token meter.

A campaign author can derive a catalog from this JSON and register another
bounded field job (for example, field `text`, id `job-field-text`, objective
`Reject whitespace-only text values on upsert while preserving nonblank inputs.`).
Supply its reviewed digest with the campaign inputs. The host requires the same
preprovisioned assets. Only registered evaluator families, immutable repository
revision, permitted file and matching evaluator digests are accepted. An
entirely new evaluator or broader write scope requires a code review. Worker
output cannot add a task to the current menu. Receipts and evidence link each
accepted patch to the catalog and task hashes. A mixed continuation restores
the worker checkpoint and verified research predecessor summaries separately
from the current permissions and budget.

### Parallel catalog workers (review pilot)

The serial mixed commission remains the default. To run only registered catalog
workers concurrently, supply `--async-policy FILE --async-policy-sha256 DIGEST`
and `--worker-only`. The following example is for a new **disposable** campaign
that already has an approved brief and the product-worker inputs described above:

```sh
python -m campaigns.jev.commission "$CAMPAIGN" "$NEW_TRANCHE" \
  --role-config "$ROLES" --token-limit 500000 --token-limit-mode soft --worker-only \
  --worker-catalog campaigns/jev/worker-catalog.json \
  --worker-catalog-sha256 3ca807a02350ec10bd82398801376045251c8cd785b7bfe2d2e44dfd4b18f3b0 \
  --async-policy campaigns/jev/async-policy.json \
  --async-policy-sha256 0d19611e0ccc7fbc1a52f391541676e9de32208fc675e2fe9b93288a838e6d12
python -m campaigns.jev.async_workers "$CAMPAIGN" "$NEW_TRANCHE"
```

For an existing campaign use its verified predecessor and saved cap. The policy
pins the dependency graph, concurrency, planner turn limit, and estimated
reservation per session. An optional smaller emergency call limit still applies.
The controller persists the accepted job ID before launching the worker. It can
ask the mastermind for another independent selection while the first job runs.
A waiting controller sleeps on completions. A dependent task becomes available
only after all its declared predecessors pass. Jobs produce separate patches
against the same immutable baseline; a dependency does not compose patches.
A final review can receive completion events when admission budget remains.
The read-only status command can run while the commission holds its writer lock.

Optional policy keys, illustrated here as a JSON fragment:

```json
{
  "role_limits": {"mastermind": 200000, "worker": 100000},
  "job_limits": {"job-cli-arity": 16000, "job-field-id": 20000}
}
```

Role ceilings are totals across the **campaign**, including earlier tagged
receipts. Once set, a new tranche cannot silently remove or raise them. The
example job limits apply to the individually registered job within this
tranche. A quote exceeding its job limit is never admitted. Admission checks
the shared campaign cap, role headroom and outstanding reservations in one
SQLite write transaction. Untagged historical usage blocks installing a role
cap. Omitting these options in a campaign that has never used them preserves
the existing accounting policy. The legacy serial path observes saved role
exhaustion; concurrent reservations are an async feature.

Subscription usage arrives after a call. An underestimated call can overshoot
its reservation or allowance; ARC charges its actual input and output. Already
admitted work can finish evaluation; a crossed campaign ceiling blocks new
starts. Cached input is included in input. Missing cached counts and unresolved
model IDs are shown as unavailable. No estimate of subscription balance or price
is derived from these counters.

Each evaluator retains its original CPU, memory, process, image, network and
timeout restrictions. At two worker slots, provision up to four CPU cores and
4 GiB memory for the evaluators, plus separate room for CLI sessions. Dispatch
closes after 20 minutes; already admitted sessions have their own deadlines.
The controller owns the campaign and tranche locks until admitted work drains.
A recorded answer may be evaluated on restart without another provider call.
A crash with an ambiguous invocation or evaluation blocks new admission and
requires reconciliation. Result replay uses the durable events and charges.
This pilot has no automatic recovery for an ambiguous external process.

Before lab deployment, integrate against the current reviewed launcher,
preserving its preflight and policy pins. Demonstrate concurrency-safe Podman
image cleanup and dedicated login-volume use with synthetic profiles first.
Confirm independent resource capacity, protected profile isolation and a clean
idle campaign. No change to a live ledger is required to run the offline
transport test. From the configured offline build environment use
`ARC_RUN_PRODUCT_FIXTURE=1 python -m unittest discover -s tests -p test_async_workers.py`
with the checksum-pinned CLI on PATH.

On the combined compact-handoff review branch, add `--compact-handoff` to
the parallel catalog command. The controller sends each newly completed
worker verdict and patch digest once, on the next admitted mastermind turn.
The job list retains the earlier job ID and state. Historical evidence stays
indexed by checksum. Use `--recall-evidence SHA256` at launch to include a
verified historical aggregate. If the controller dies during delivery and the
provider outcome is ambiguous, recovery blocks further calls. The launcher
preflight and per-operation launch journal apply to both roles.

### Shared login for parallel Codex calls (staging)

By default the parallel controller mounts the existing dedicated ARC login
volume in each CLI container. Each call still has its own temporary work
directory, network sandbox, operation ID and receipt. Enrollment is unnecessary
when the dedicated profile is already signed in. Both launcher images must be
staged at their exact digests. Serial commissions keep their existing launcher.

With Codex 0.173.0, separate processes can share current credentials. In a
rootless two-process mock, simultaneous refresh sent the same generation twice.
One exchange succeeded and one received a reuse rejection. A fresh auth read
recovered the persisted successor without another exchange. The mock issuer
kept the successor valid; live issuers may behave differently.

ARC runs login status before exec. That status does not expose an authoritative
structured stale-refresh rejection. An exec error also cannot establish that
inference never started. Accordingly ARC adds **zero automatic retries** on
either path. An unknown usage receipt blocks further admissions until reconciled.
Never replay a task to repair a login.

### Optional exclusive login slots

To request exclusive slots, add `"login_profile": "exclusive"` to the
operator-owned async policy and update the policy digest. The default is
`"shared"`. Apply a changed contract only to a fresh tranche.

In exclusive mode the controller requires one slot for the mastermind and one per
configured worker. With two workers the fixed names are `mastermind`,
`worker-1` and `worker-2`. The ledger records the assigned slot for each
operation. A busy or unverified slot stops the launch. A different slot is
never tried after assignment. Serial commissions retain the original launcher.

Before enabling this branch, stage the two immutable Alpine and curl
references in `runner/preflight` and the reviewed, locally built status image
ID in `runner/profile-slot.sh`. Run the dummy-volume test with
`bash tests/profile-slot-podman.sh`. At an approved enrollment boundary the
operator runs the following in a private terminal for **each explicit slot**,
using the same authorized ChatGPT account and subscription:

```sh
./runner/preflight slot-device-login mastermind
./runner/preflight slot-ready mastermind
```

Repeat with the required worker slot names. Enrollment creates a new labeled
Podman volume and refuses to overwrite an existing one. Each profile starts
empty. A signed-out, missing or incorrectly labeled slot blocks execution.
The status check uses the pinned CLI offline with a read-only profile.
After all slots pass, use the normal pinned async commission command. Use
the same OS login, home, rootless storage and local lease filesystem across
launchers. External processes must never mount these dedicated volumes.

A claim is a private directory under `~/.local/state/arc-profile-slots-v1`.
A normal result releases it after Podman confirms no container references
the volume. A killed launcher or ambiguous timeout quarantines the slot.
Recovery requires stopping dispatch, reaping the wrapper and descendants
(including pending Podman clients), verifying no container references that
specific volume, and reconciling the existing operation before explicitly
clearing its claim. A PID lookup, elapsed timeout, or empty container list
alone is insufficient. Keep dispatch disabled if those proofs are unavailable.
A race after the initial readiness check may strand an unknown operation;
use the existing audited ledger process. Releasing a profile never settles
a provider receipt.

The commission supports per-role inference adapters. See the [v1 backend contract](../../docs/inference-backends.md).
