"""Produce a compact operator report from recorded evidence only."""


def markdown(r):
    lines = [
        f"# {r['manifest']['question']}",
        "",
        f"Campaign {r['id']} · {r['state']}",
        "",
        "| Candidate | Decision | Errors on development queries | Key inspections, baseline → candidate |",
        "|---|---|---:|---:|",
    ]
    for job in r["jobs"]:
        ev = r["evidence"].get(job["artifact"])
        if not ev:
            lines.append(f"| {job['method']} | {job['state']} | — | — |")
            continue
        raw = ev["raw"]
        treatment = raw[job["method"]]
        base = sum(x["inspections"] for x in raw["scan"])
        actual = sum(x["inspections"] for x in treatment)
        errors = sum(x["errors"] for x in treatment)
        lines.append(
            f"| {job['method']} | {job['reason']} | {errors} | {base} → {actual} |"
        )
        lines.append("")
    lines += [
        "",
        f"Charged trials: {r['usage']['trial_units_charged']}/{r['manifest']['max_trials']}. "
        f"Charged Codex sessions: {r['usage']['codex_sessions']}. GPU seconds: 0.",
        "",
        "The fixture counts include preprocessing. Elapsed time is diagnostic and sensitive to host load.",
        "Replay the exported measurements with `python3 -I replay.py` in the extracted bundle.",
    ]
    return "\n".join(lines)
