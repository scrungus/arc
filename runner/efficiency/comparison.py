"""Offline before/after analysis. Accept only sanitised invocation data."""

from collections import defaultdict
import json
from pathlib import Path
import sys

from .metrics import summary
from .report import aggregate, report

CATEGORIES = {"evidence", "judgement", "administration", "mixed"}


def admission(receipts, remaining, reservation, headroom):
    if any(type(v) is not int or v <= 0 for v in (remaining, reservation, headroom)):
        raise ValueError("Positive allowance, reservation and headroom required")
    if any(r.get("state") not in ("finished", "failed") for r in receipts):
        raise ValueError("Unresolved earlier usage")
    spent = summary(receipts, (0, 0, 0))["tokens"] if receipts else 0
    return spent + reservation + headroom <= remaining


def invocation(key, receipt, disposition=None):
    """Export metering only. Dispositions come from the matching ledger operation."""
    from arc_lab.controller.mcp.registry import TOOLS

    steps = receipt["telemetry"]["steps"]
    if not steps or receipt["state"] not in ("finished", "failed"):
        raise ValueError("Unresolved usage")
    fields = (
        "input_tokens",
        "output_tokens",
        "cached_input_tokens",
        "reasoning_output_tokens",
    )
    allowed = set(TOOLS) | {
        "commandExecution",
        "fileChange",
        "webSearch",
        "contextCompaction",
        "other",
    }
    clean = [
        dict(
            usage={k: s["usage"][k] for k in fields},
            actions=[a if a in allowed else "other" for a in s["actions"]],
        )
        for s in steps
    ]
    row = dict(
        key=key,
        role=receipt["role"],
        state=receipt["state"],
        steps=clean,
        model_steps=len(clean),
        first_input=clean[0]["usage"]["input_tokens"],
        first_cached=clean[0]["usage"]["cached_input_tokens"],
        seconds=receipt["wall_ms"] / 1000,
        **{k: receipt[k] for k in fields},
    )
    if (
        disposition
        and disposition["role"] == "mastermind"
        and disposition["status"] == "committed"
    ):
        from arc_lab.controller.continuity import fingerprint

        if (
            row["role"] != "mastermind"
            or row["state"] != "finished"
            or disposition["digest"] != fingerprint(receipt["submission"])
        ):
            raise ValueError("Decision mismatch")
        row["decision"] = key
        if not clean[-1]["actions"]:
            clean[-1]["reviewed"] = "judgement"
    breakdown([row], (0, 0, 0))
    return row


def classify(step):
    # Tool names alone cannot establish redundant work. Allow a reviewed
    # classification from the operator's private inspection of the trace.
    if "reviewed" in step:
        if step["reviewed"] not in CATEGORIES:
            raise ValueError("Unknown classification")
        return step["reviewed"]
    actions = set(step["actions"])
    if actions and actions <= {
        "research.get_node",
        "research.get_evidence",
        "research.compare_results",
        "knowledge.read",
        "research.get_implementation",
        "repository.read",
        "observations.inspect",
    }:
        return "evidence"
    return "mixed"


def breakdown(turns, rates):
    groups = defaultdict(list)
    decisions = set()
    seen = {}
    for turn in turns:
        if turn["key"] in seen:
            if seen[turn["key"]] != turn:
                raise ValueError("Conflicting invocation")
            continue
        seen[turn["key"]] = turn
        if turn.get("decision"):
            decisions.add(turn["decision"])
        steps = turn.get("steps") or []
        if not steps:
            raise ValueError("Missing step receipts")
        rows = [dict(s["usage"], key=f"{turn['key']}/{i}") for i, s in enumerate(steps)]
        summary(rows, rates)
        for field in (
            "input_tokens",
            "cached_input_tokens",
            "output_tokens",
            "reasoning_output_tokens",
        ):
            if sum(r[field] for r in rows) != turn[field]:
                raise ValueError("Step mismatch")
        for row, step in zip(rows, steps):
            groups[classify(step)].append(row)
    totals = {key: summary(rows, rates) for key, rows in groups.items()}
    admin = totals.get("administration", {})
    return dict(
        decisions=len(decisions),
        totals=totals,
        admin_per_decision={
            k: admin.get(k, 0) / len(decisions)
            for k in ("turns", "tokens", "weighted_credits")
        }
        if decisions
        else None,
        mixed_share=totals.get("mixed", {}).get("tokens", 0)
        / summary(list(seen.values()), rates)["tokens"],
    )


def ratios(values):
    out = {}
    for stage in ("A", "B", "C", "B+C"):
        arc, cli = [values.get(f"{arm}/{stage}", {}) for arm in ("arc", "cli")]
        out[stage] = {
            k: arc[k] / cli[k] if arc.get(k) is not None and cli.get(k) else None
            for k in ("tokens_per_success", "weighted_per_success")
        }
    return out


def describe(trials, rates):
    result = report(trials, rates)
    for (arm, stage), rows in aggregate(trials).items():
        group = result[f"{arm}/{stage}"]
        turns = list({t["key"]: t for row in rows for t in row["usage"]}.values())
        group.update(
            seconds=sum(t["seconds"] for t in turns),
            opening_misses=sum(t["first_input"] - t["first_cached"] for t in turns),
            steps=sum(t["model_steps"] for t in turns),
            uncached=group["input_tokens"] - group["cached_input_tokens"],
        )
        if stage != "B+C":
            group["quality"] = [
                dict(
                    pair=r["pair"],
                    read_ns=r.get("read_ns"),
                    mixed_ns=r.get("mixed_ns"),
                    speedup=r["quality"].get("speedup"),
                    peak_kib=r["quality"].get("rss_kib"),
                )
                for r in rows
            ]
        if all(t.get("steps") for t in turns):
            group["purpose"] = {
                role: breakdown([t for t in turns if t["role"] == role], rates)
                for role in sorted({t["role"] for t in turns})
            }
    return dict(groups=result, ratios=ratios(result))


def compare(data):
    old = json.loads(Path(__file__).with_name("results.json").read_text())
    rows = data["trials"]
    seeds = {}
    keys = set()
    for row in rows:
        if (
            row["arm"] not in ("arc", "cli")
            or row["passed"] is not row["quality"]["passed"]
        ):
            raise ValueError("Invalid arm or inconsistent grade")
        if seeds.setdefault(row["pair"], row["seed"]) != row["seed"]:
            raise ValueError("Mismatched seed")
        keys.add((row["pair"], row["arm"], row["stage"]))
    if len(set(seeds.values())) != len(seeds) or len(seeds) > 4:
        raise ValueError("Require a fresh seed per pair")
    required = {
        (p, arm, stage) for p in seeds for arm in ("arc", "cli") for stage in ("A", "B")
    }
    # Keep unfinished B sequences outside the matched comparison.
    pending = {
        (r["pair"], r["arm"])
        for r in rows
        if r["stage"] == "B" and r["passed"] and (r["pair"], r["arm"], "C") not in keys
    }
    complete = len(seeds) == 4 and required <= keys and not pending
    unmatched = [
        r
        for r in rows
        if (
            r["pair"],
            "cli" if r["arm"] == "arc" else "arc",
            "A" if r["stage"] == "A" else "B",
        )
        not in keys
        or (r["stage"] != "A" and any(pair == r["pair"] for pair, _ in pending))
    ]
    rows = [r for r in rows if r not in unmatched]
    before = describe(old["trials"], old["rates"])
    after = describe(rows, old["rates"])
    change = {}
    for key, prior in before["groups"].items():
        value = after["groups"].get(key, {})
        change[key] = {
            k: value[k] / prior[k] - 1 if value.get(k) is not None else None
            for k in ("tokens_per_success", "weighted_per_success")
        }
    costs = {}
    owners = {}
    for group, items in (
        ("trials", [t for row in rows for t in row["usage"]]),
        ("setup", data["setup"]),
        ("unpaired", data["unpaired"] + [t for row in unmatched for t in row["usage"]]),
    ):
        for t in items:
            if owners.setdefault(t["key"], group) != group:
                raise ValueError("Double attribution")
        costs[group] = summary(items, data["rates"])["tokens"] if items else 0
    return dict(
        complete=complete,
        historical=before,
        current_at_historical_rates=after,
        fractional_change=change,
        current=describe(rows, data["rates"]),
        costs=costs,
        total=sum(costs.values()),
    )


if __name__ == "__main__":
    print(json.dumps(compare(json.load(sys.stdin)), indent=2))
