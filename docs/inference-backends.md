# Inference backends (v1)

The Jev commission uses the same adapter interface for a mastermind decision and a worker
artifact. The default for both roles is the pinned Codex launcher. Select an adapter
per role with `--mastermind-backend` and `--worker-backend`. The only other registered
choice is `fixture`, a credential-free test implementation with synthetic usage.
Use disposable campaigns with it. For example, given a prepared campaign:

```sh
python -m campaigns.jev.commission "$CAMPAIGN" "$TRANCHE" --compact-handoff \
  --enable-worker-task rank-key --token-limit 20 \
  --mastermind-backend fixture --worker-backend fixture
```

**Implementing an adapter.** Implement the `Backend` protocol in
`arc_lab/inference.py`. Advertise capabilities, provide a bounded local readiness
check, and translate one request into one result or failure. Register a reviewed
factory in the commission's fixed backend registry. The operator selects its name.
The bundled `campaigns/jev/fixture_inference.py` is a working example.

```python
class StaticDecision:
    capabilities = Capabilities(frozenset({"decision-json"}))

    def ready(self):
        pass

    def infer(self, request, record_launch):
        value = {"choice": "stop", "rationale": "fixture", "alternatives": "none",
                 "prediction": "no further trials"}
        return Result(value, Usage(counters={"input_tokens": 3, "output_tokens": 1}),
                      digest(encode(value)))
```

**Request and authority.** A request carries the controller operation ID, role,
task/context packet, expected JSON artifact or decision, optional model and effort,
allowed relative artifact paths, and timeout (1–350 seconds). The packet supplies the exact task-specific fields.
The only permitted workspace mode in v1 is `none`, with no tools. A worker returns
structured patch data from supplied source; the controller applies it to a separate
snapshot and invokes the registered evaluator. Claiming editing or shell support
cannot expand the approved scope. The controller checks role capabilities before
admission and checks the request again at invocation. Programmatic adapters are
trusted controller code; this Python protocol does not sandbox arbitrary plugins.

**Readiness and receipts.** Readiness must neither launch inference nor consume
budget. The adapter owns authentication, transport, provider IDs, output decoding
and launch cleanup. The controller owns admission, operation identity, accounting,
decision validation and promotion. On success return a JSON object, a digest of
the received output and a usage receipt. Report a resolved model only with
transport evidence. Use final attributable input/output totals for this operation.
Cached input is a subset. Omit missing counters; never synthesize zero for an
unknown response. Partial observations (`final=False`) cannot settle a reservation.
If a provider reports cumulative session counters, the adapter must reconcile
them against a verified baseline before returning operation totals. V1 launches
fresh calls and provides no generic resume or retry. A backend without its own
receipt ID can use the controller operation ID. Namespace adapter-supplied IDs to avoid collisions across providers. Only a verified final zero settles as zero; Codex default zero counters remain unknown. Existing database column names
remain for historical replay.

**Termination.** Honor the request timeout at the transport. Codex retains its
90s inference deadline and 350s outer cleanup bound; a shorter requested outer
timeout is forwarded. A pre-launch cancellation starts no adapter. On failure or
deadline return a typed `Failure` with any verified final usage. An ambiguous
exit leaves usage unresolved and blocks further admissions. Replay of a terminal
receipt is idempotent. V1 has no cross-provider in-flight cancellation handshake.
Never resubmit a possibly executed request to recover its result. These receipts
carry no pricing or provider quota-window assumptions.
