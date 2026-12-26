"""Aggregate sanitised per-invocation deltas. No provider calls or billing changes."""

from arc_lab.token_usage import counts


def delta(total, previous=None):
    """Subtract a verified same-thread cumulative baseline before aggregation."""
    if counts(total) is None or (previous is not None and counts(previous) is None):
        raise ValueError("Unconfirmed receipt")
    result = {}
    for key in (
        "input_tokens",
        "output_tokens",
        "cached_input_tokens",
        "reasoning_output_tokens",
    ):
        if key in total and (previous is None or key in previous):
            result[key] = total[key] - (previous or {}).get(key, 0)
    if counts(result) is None:
        raise ValueError("Inconsistent cumulative counters")
    return result


def summary(receipts, rates):
    """One model and speed per group. Rates are per million tokens."""
    unique = {}
    for row in receipts:
        key = row["key"]
        if not key or unique.setdefault(key, row) != row:
            raise ValueError("Conflicting invocation receipt")
    if not unique:
        raise ValueError("No receipts")
    incoming = outgoing = cached = 0
    measured = True
    for row in unique.values():
        if counts(row) is None:
            raise ValueError("Missing or inconsistent usage")
        incoming += row["input_tokens"]
        outgoing += row["output_tokens"]
        measured &= "cached_input_tokens" in row
        cached += row.get("cached_input_tokens", 0)
    uncached_rate, cached_rate, output_rate = rates
    cost = (
        (incoming - cached) * uncached_rate
        + cached * cached_rate
        + outgoing * output_rate
    )
    return {
        "turns": len(unique),
        "tokens": incoming + outgoing,
        "input_tokens": incoming,
        "cached_input_tokens": cached if measured else None,
        "output_tokens": outgoing,
        "weighted_credits": cost / 1_000_000 if measured else None,
    }


def weekly_change(before, after):
    """Return observable movement only. Concurrent account use can confound it."""
    if not before or not after or before["reset"] != after["reset"]:
        return None
    if not before["sampled"] <= after["sampled"] < after["reset"]:
        return None
    if not 0 <= before["used"] < after["used"] <= 100:
        return None
    return after["used"] - before["used"]
