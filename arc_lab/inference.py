"""Version 1, fresh bounded inference. Adapters receive data, never controller authority."""

from dataclasses import dataclass
from typing import Callable, Protocol
from pathlib import PurePosixPath
import re
from .bounded_loop import digest, encode
from .token_usage import counts
from . import source_edits


@dataclass(frozen=True)
class Request:
    role: str
    context: dict
    output_contract: str
    model: str | None = None
    effort: str | None = None
    timeout_seconds: int = 350
    workspace: str = "none"
    tools: tuple = ()
    version: int = 1
    cancelled: bool = False
    operation_id: str | None = None
    artifact_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class Usage:
    # Only final attributable counts may settle a reservation. Opaque ID for dedup.
    receipt_id: str | None = None
    counters: dict | None = None
    final: bool = True


@dataclass(frozen=True)
class Result:
    value: dict
    usage: Usage
    output_sha: str
    resolved_model: str | None = None


class Failure(RuntimeError):
    def __init__(self, kind, usage=Usage(), *, output_sha=None, subtype=None):
        super().__init__(kind)
        self.subtype = subtype
        self.kind, self.usage, self.output_sha = kind, usage, output_sha


@dataclass(frozen=True)
class Capabilities:
    contracts: frozenset[str]
    workspace_modes: tuple = ("none",)
    tools: tuple = ()
    model_selection: bool = False
    effort_selection: bool = False


class Backend(Protocol):
    capabilities: Capabilities

    def ready(self) -> None: ...
    def infer(self, request: Request, record_launch: Callable | None) -> Result: ...


def validate(backend, request):
    # Operator ceiling is independent of what the adapter advertises.
    if (
        request.version != 1
        or request.role not in ("mastermind", "worker")
        or request.workspace not in ("none", "registered-source")
        or (request.workspace == "registered-source" and (request.role != "worker" or request.artifact_paths != ("src/main.rs",)))
        or request.tools
        or type(request.timeout_seconds) != int
        or not 1 <= request.timeout_seconds <= 350
        or request.workspace not in backend.capabilities.workspace_modes
        or (request.model is not None and not backend.capabilities.model_selection)
        or (request.effort is not None and not backend.capabilities.effort_selection)
        or request.output_contract
        != ("decision-json" if request.role == "mastermind" else "artifact-json")
        or (request.role != "worker" and request.artifact_paths)
        or any(
            not isinstance(p, str)
            or not p
            or PurePosixPath(p).is_absolute()
            or ".." in PurePosixPath(p).parts
            for p in request.artifact_paths
        )
        or request.output_contract not in backend.capabilities.contracts
    ):
        raise ValueError("unsupported inference contract or authority")


def request_for(packet, profile, operation_id=None):
    role = profile["role"]
    return Request(
        role,
        packet,
        "decision-json" if role == "mastermind" else "artifact-json",
        profile.get("requested_model"),
        profile.get("requested_effort"),
        operation_id=operation_id,
        workspace="registered-source" if (profile.get("backend") == "codex-snapshot"
            and packet.get("path") == "src/main.rs" and source_edits.enabled(packet)) else "none",
        artifact_paths=(packet["path"],)
        if role == "worker" and "path" in packet
        else (),
    )


def invoke(backend, request, account, profile):
    validate(backend, request)
    if request.cancelled:
        raise Failure("cancelled_before_launch")

    def observe(usage):
        receipt = dict(profile)
        identity = usage.receipt_id or request.operation_id
        counters = dict(usage.counters or {})
        if (
            usage.final
            and counters.get("input_tokens") == counters.get("output_tokens") == 0
        ):
            counters["arc_verified_zero"] = True
        if usage.final and identity and counts(counters) is not None:
            receipt.update(thread=identity, usage=counters)
        account(receipt)
        return receipt

    try:
        result = backend.infer(request, getattr(account, "launch_phase", None))
    except Failure as exc:
        observe(exc.usage)
        raise
    receipt = observe(result.usage)
    if result.resolved_model is not None:
        receipt["resolved_model"] = result.resolved_model
    if not isinstance(result.value, dict) or not re.fullmatch(
        r"[0-9a-f]{64}", result.output_sha
    ):
        raise Failure("invalid_output", result.usage, output_sha=result.output_sha)
    return result.value, dict(
        receipt, output_sha=result.output_sha, input_sha=digest(encode(request.context))
    )
