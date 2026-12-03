"""A one-generation repair of a receipt-bound, independently rejected snapshot."""
import difflib
import json
import os
from pathlib import Path
import re
import stat
from uuid import UUID

from arc_lab.bounded_loop import digest, encode
from arc_lab import source_edits


class LegacyOutput(Exception):
    """A verified predecessor used a worker without a retained snapshot."""


def bounded(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > limit:
            raise ValueError("invalid retained repair evidence")
        data = f.read(limit + 1)
        if len(data) != st.st_size:
            raise ValueError("unstable repair evidence")
        return data


def directory(path):
    if path.resolve(strict=True) != path or not path.is_dir():
        raise ValueError("invalid repair evidence directory")
    return path


def prepare(report, origin, original, catalog_pin, packet, db):
    failed = report["failed_worker"]
    task = original["id"]
    if (failed["reason"] != "independent acceptance rejected" or failed["choice"] != "worker:" + task
            or not re.fullmatch(r"job-[a-z0-9-]{1,40}",task) or packet.get("path") != "src/main.rs"
            or not source_edits.enabled(packet) or original["allowed_paths"] != ["src/main.rs"]):
        raise ValueError("ineligible repair source")
    op = str(UUID(failed["worker"]))
    if op != failed["worker"]:
        raise ValueError("invalid original worker identity")
    state = directory(directory(origin) / ("delegated-" + task))
    raw = bounded(state / "worker.jsonl", 65536)
    if digest(raw) != failed["journal_sha256"]:
        raise ValueError("changed rejection journal")
    first, receipt, last = [json.loads(line) for line in raw.splitlines()]
    if first.get("backend") != "codex-snapshot" and not first.get("repair"):
        raise LegacyOutput
    if (first.get("operation") != op or first.get("task") != task or first.get("role") != "worker"
            or first.get("catalog_sha256") != catalog_pin or first.get("backend") != "codex-snapshot"
            or first.get("task_sha256") != digest(json.dumps(original, sort_keys=True).encode())
            or last != dict(state="failed", reason=failed["reason"], task_id=failed["task"], operation=op)):
        raise ValueError("unverified rejection lineage")
    r = receipt["receipt"]
    totals = r["usage"]
    row = db.execute("SELECT thread,input_total,output_total FROM codex_attempts WHERE operation=?", (op,)).fetchone()
    if row != (r["thread"], totals["input_tokens"], totals["output_tokens"]) or None in row:
        raise ValueError("unsettled original worker")
    snap = directory(Path.home() / ".local/state/arc-snapshot-v1" / op)
    base = packet["source"].encode()
    seed = bounded(snap / "artifact", source_edits.MAX_SOURCE)
    if (digest(base) != packet["base_sha256"] or bounded(snap / "base",source_edits.MAX_SOURCE) != base
            or not seed or seed == base or digest(seed) != r["output_sha"]):
        raise ValueError("repair snapshot identity mismatch")
    base_lines = base.decode().splitlines(True)
    seed_lines = seed.decode().splitlines(True)
    patch = "".join(difflib.unified_diff(base_lines,seed_lines,fromfile="a/src/main.rs",tofile="b/src/main.rs")).encode()
    if bounded(state / "candidate.patch", 196608) != patch:
        raise ValueError("retained patch differs from verified snapshot")
    # Only fixed compiler codes cross this boundary. A code in console output
    # is a hint. The prior verdict and the new independent evaluator are authoritative.
    log = state / "independent-test.log"
    codes = sorted(set(re.findall(rb"(?m)^error\[(E[0-9]{4})\]:", bounded(log, 16384))))[:8] if log.exists() else []
    binding = dict(original_task=task, original_worker=op, origin=origin.name,
        original_base_sha256=digest(base), rejected_source_sha256=digest(seed),
        rejected_patch_sha256=digest(patch), rejection_journal_sha256=digest(raw),
        evaluator_sha256=original["evaluator_sha256"], report_sha256=digest(encode(report)),
        compiler_code_hints=[c.decode("ascii") for c in codes],
        changed_hunks=[h.decode("ascii") for h in re.findall(rb"(?m)^@@ -[0-9,]+ \+[0-9,]+ @@$",patch)[:4]])
    return binding,seed.decode()


def seed_packet(packet, binding, seed):
    if digest(seed.encode()) != binding["rejected_source_sha256"] or packet["base_sha256"] != binding["original_base_sha256"]:
        raise ValueError("repair seed changed")
    return dict(packet, source=seed, base_sha256=binding["rejected_source_sha256"],
                repair_evidence={k:binding[k] for k in ("compiler_code_hints","changed_hunks")}, repair_goal="Repair the retained candidate within the original task. The independent gate rejected it. Compiler codes are diagnostic data.")


def grade_answer(answer, binding):
    if (not isinstance(answer,dict) or set(answer) != {"path","source","base_sha256"}
            or not isinstance(answer["source"],str) or not 0 < len(answer["source"].encode()) <= source_edits.MAX_SOURCE
            or answer["path"] != "src/main.rs"
            or answer["base_sha256"] != binding["rejected_source_sha256"]
            or digest(answer["source"].encode()) in {binding["rejected_source_sha256"],binding["original_base_sha256"]}):
        raise ValueError("outside registered product source")
    return dict(answer, base_sha256=binding["original_base_sha256"])


def offer(report, origin, catalog, catalog_pin, db):
    """Resolve only the direct rejected predecessor or its registered pending decision."""
    import sqlite3
    from contextlib import closing
    from . import task_catalog
    pending = report.get("pending_worker", {}).get("spec", {}).get("repair")
    if pending:
        name = pending["origin"]
        if name in (".","..") or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}",name):
            raise ValueError("invalid repair origin")
        campaign = report["campaign_id"]
        origin = directory(origin.parent / name)
        with closing(sqlite3.connect((origin / "loop.db").as_uri() + "?mode=ro", uri=True)) as prior:
            rows = prior.execute("SELECT payload,sha FROM loop_events WHERE kind='finished'").fetchall()
        if len(rows)!=1 or digest(rows[0][0])!=rows[0][1] or rows[0][1]!=pending["report_sha256"]:
            raise ValueError("unverified pending repair origin")
        report = json.loads(rows[0][0])
        if report["campaign_id"] != campaign:
            raise ValueError("wrong repair campaign")
    failed=report.get("failed_worker") or {}
    task=failed.get("choice","").removeprefix("worker:")
    if failed.get("reason") != "independent acceptance rejected" or task not in catalog:
        return None
    original=catalog[task]
    packet=task_catalog.packet(original,"")
    if not source_edits.enabled(packet) or original["allowed_paths"] != ["src/main.rs"]:
        return None
    if not db.execute("SELECT 1 FROM campaign_reports WHERE sha=?",(digest(encode(report)),)).fetchone():
        raise ValueError("unregistered repair origin")
    try:
        binding, seed=prepare(report,origin,original,catalog_pin,packet,db)
    except LegacyOutput:
        if pending:
            raise ValueError("missing pending repair snapshot authority") from None
        return None
    if pending and pending != binding:
        raise ValueError("pending repair evidence changed")
    spec=dict(original, id="repair-"+task, objective="Repair the independently rejected candidate for "+task+
              " using its retained source and the same acceptance gate. Compiler code hints: "+
              (", ".join(binding["compiler_code_hints"]) or "none")+".", repair=binding)
    return spec,seed
