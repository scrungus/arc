"""Extract human-authored research sections; permissions stay operator-owned."""

import re


def sections(markdown):
    headings = {
        "motivation",
        "scope",
        "non-goals",
        "hypotheses",
        "success criteria",
        "falsification criteria",
        "deliverables",
        "baselines",
        "evaluation",
        "provenance",
        "milestones",
        "open questions",
    }
    kept = {}
    current = None
    for line in markdown.splitlines():
        match = re.match(r"^#{1,6}\s+(.+?)\s*$", line)
        if match:
            current = match.group(1).lower().strip(":")
            continue
        if current in headings and line.strip():
            kept.setdefault(current, []).append(line.strip())
    return {k: "\n".join(v) for k, v in kept.items()}
