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
