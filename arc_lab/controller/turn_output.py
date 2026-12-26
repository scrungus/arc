"""Strict final responses for ordinary research turns. No database dependencies."""

import json
from .mcp import registry as r


def obj(**fields):
    return dict(
        type="object",
        properties=fields,
        required=list(fields),
        additionalProperties=False,
    )


def optional(field):
    return {"anyOf": [field, {"type": "null"}]}


def schema(role):
    if role == "worker":
        return obj(
            report=r.TEXT,
            method=r.NAME,
            checks=r.TEXT,
            limitations=r.TEXT,
            sources=r.IDS,
            finding=optional(
                obj(
                    title=r.NAME,
                    body=r.TEXT,
                    limitations=r.TEXT,
                    sources=r.IDS,
                    existing=optional(r.ID),
                )
            ),
        )
    if role != "mastermind":
        raise ValueError("Unknown structured role")
    fields = r.TOOLS["investigations.create"][2]["inputSchema"]["properties"]
    experiment = obj(
        question=r.NAME,
        inputs=r.NAME,
        protocol=r.NAME,
        novelty=r.NAME,
        method=optional(r.ID),
    )
    assignment = obj(
        title=r.NAME,
        body=r.TEXT,
        expected_output=fields["expected_output"],
        targets=r.TARGETS,
        rationale=r.TEXT,
        alternative=optional(r.NAME),
        sources=r.IDS,
        depends_on=r.IDS,
        replicates=optional(r.ID),
        experiment=optional(experiment),
        combine=r.IDS,
        environment_requirements=dict(
            r.REQUIREMENTS,
            description="Leave empty unless requesting installation of an approved tool. Put execution constraints in body.",
            items=dict(r.REQUIREMENTS["items"], pattern="^[a-z][a-z0-9_-]{0,47}@[a-zA-Z0-9._+-]{1,80}$"),
        ),
        early_escalations=r.WAKE["properties"]["early_escalations"],
    )
    return obj(
        decision=dict(r.NAME, enum=["assign", "assess", "wait"]),
        report=r.TEXT,
        sources=r.IDS,
        assignments=dict(type="array", items=assignment, maxItems=8),
    )


def unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("Duplicate field")
    return dict(pairs)


def extract(result, role):
    """Keep a malformed final separate from a failed or unmetered invocation."""
    if result["state"] != "finished":
        return
    value = result["value"]
    try:
        payload = json.loads(value["report"], object_pairs_hook=unique)
        r.validate(schema(role), payload)
        value["report"] = payload["report"]
        if role == "worker":
            value["report"] += "".join(
                "\n" + field.title() + " — " + payload[field]
                for field in ("method", "checks", "limitations")
            )
        result["submission"] = payload
    except (ValueError, KeyError, TypeError, RecursionError):
        result["submission"] = {}
