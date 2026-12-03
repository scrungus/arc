"""Local fixed adapter for commission integration tests; usage is synthetic."""

from uuid import uuid4
from arc_lab.bounded_loop import digest, encode
from arc_lab.inference import Capabilities, Result, Usage


class Fixture:
    capabilities = Capabilities(frozenset({"decision-json", "artifact-json"}))

    def ready(self):
        pass

    def infer(self, request, record_launch):
        packet = request.context
        if request.role == "worker":
            if "guard_fullmatch" in packet:
                value = dict(
                    path=packet["path"],
                    base_sha256=packet["base_sha256"],
                    guard='if std::env::args().count() != 2 { return Err("usage".into()); }',
                )
            else:
                value = {"expression": "(-score, doc_id)"}
        else:
            available = packet.get("available", {})
            choice = next(
                (k for k in available if k in ("worker:rank-key", "worker:job-cli-arity", "job-cli-arity", "worker:jev-cli-arity")),
                "stop",
            )
            value = dict(choice=choice, prediction="fixed fixture decision")
            if "jobs" not in packet:
                value.update(rationale="fixture", alternatives="stop")
        return Result(
            value,
            Usage("fixture-" + str(uuid4()), dict(input_tokens=3, output_tokens=1)),
            digest(encode(value)),
        )
