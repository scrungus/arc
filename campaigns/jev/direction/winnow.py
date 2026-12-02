"""One bounded Winnow comparison using the original development evaluator."""

import json
import statistics
from pathlib import Path
from . import profile as direction
from .fixture import cases, score
from ..typed.prepare import hashfile, ARCHIVE

ENVIRONMENT = "jev-winnow-gpu"
VERSION = "winnow-direction@1"
MODEL = "winnow:e4b"
WEIGHTS = "840e3f50e5a9c218727f44e121d1b37cc9e2c3b318c8eb422ba6ef2e27b618a2"


LAYA_WEIGHTS = "891102d372688fc2a094dac56a384bc537b87c63f21f9f3dac0be2b7cbc8d86c"


def contract(root, laya=False):
    pin = direction.LAYA_MANIFEST if laya else direction.WINNOW_MANIFEST
    weights = LAYA_WEIGHTS if laya else WEIGHTS
    manifest = (
        root
        / "models/manifests/ollaya.dev/library"
        / ("laya/en" if laya else "winnow/e4b")
    )
    if hashfile(manifest) != pin:
        raise ValueError("unexpected model manifest")
    spec = json.loads(manifest.read_bytes())
    if spec["layers"][2 if laya else 0]["digest"] != "sha256:" + weights:
        raise ValueError("unexpected model weights")
    for layer in [spec["config"], *spec["layers"]]:
        digest = layer["digest"][7:]
        path = root / "models/blobs" / ("sha256-" + digest)
        if path.stat().st_size != layer["size"] or hashfile(path) != digest:
            raise ValueError("artifact verification failed")
    if (
        hashfile(root / "runtime.tar.zst") != ARCHIVE
        or hashfile(root / "cuda-check/pack.tar.zst") != direction.PACK
    ):
        raise ValueError("runtime verification failed")
    return dict(
        root=str(root),
        model="laya:en" if laya else MODEL,
        precision="F16" if laya else "Q8_0",
        weights=weights,
        manifest=pin,
        runtime=ARCHIVE,
        cuda=direction.PACK,
        revision={
            p.name: hashfile(p) for p in [*direction.HERE.glob("*.py"), direction.TRIAL]
        },
        split="development",
        jobs=1,
        worker_seconds=240,
    )


def setup(lab, jobs, art, *, laya=False, replay=False):
    table = "replay_trial" if replay else "laya_trial" if laya else "winnow_trial"
    if jobs != 1:
        raise ValueError("one admission required")
    pin = lab.blob(json.dumps(contract(art.resolve(), laya), sort_keys=True).encode())
    lab.db.execute(
        f"CREATE TABLE IF NOT EXISTS {table}(id INTEGER PRIMARY KEY CHECK(id=1),pin TEXT,state TEXT,evidence TEXT)"
    )
    with lab.tx():
        lab.db.execute(
            f"INSERT OR IGNORE INTO {table} VALUES(1,?,'approved',NULL)", (pin,)
        )
        if lab.db.execute(f"SELECT pin FROM {table}").fetchone()[0] != pin:
            raise ValueError("existing admission differs")
    return {
        "manifest": pin,
        "evaluator": "cache-latency@1"
        if replay
        else "laya-direction@1"
        if laya
        else VERSION,
    }


def evaluate(raw, laya=False):
    rows = raw["rows"]
    if (
        len(raw["ps"]) != 1
        or raw["ps"][0]["digest"]
        != (direction.LAYA_MANIFEST if laya else direction.WINNOW_MANIFEST)
        or raw["ps"][0]["device"] != "cuda:0"
        or raw["ps"][0]["size_vram"] <= 0
        or (laya and raw["ps"][0]["details"]["quantization_level"] != "F16")
    ):
        raise ValueError("loaded CUDA model mismatch")
    if len(rows) != len(list(cases())) or any(
        r["model"] != ("laya:en" if laya else MODEL)
        or r.get("routing")
        or r["state_truncated"] is not False
        or r["usage"]["input_tokens"] <= 0
        for r in rows
    ):
        raise ValueError("response identity or completeness mismatch")
    metrics = score(rows)
    yes = [r["answers"]["r"]["probabilities"]["yes"] for r in rows]
    for offset, name in [(1, "reversed"), (2, "unrelated")]:
        gaps = [yes[i] - yes[i + offset] for i in range(0, len(yes), 3)]
        metrics[name] = dict(
            wins=sum(x > 0 for x in gaps),
            ties=gaps.count(0),
            losses=sum(x < 0 for x in gaps),
            median_margin=statistics.median(gaps),
        )
    metrics.update(
        tokens=[
            min(r["usage"]["input_tokens"] for r in rows),
            max(r["usage"]["input_tokens"] for r in rows),
        ],
        load_seconds=sum(r["load_duration"] for r in rows) / 1e9,
        median_eval_ms=statistics.median(r["eval_duration"] for r in rows) / 1e6,
    )
    return metrics


def job(lab, prompt, evaluator, *, laya=False, replay=False):
    table = "replay_trial" if replay else "laya_trial" if laya else "winnow_trial"
    with lab.tx():
        row = lab.db.execute(
            f"SELECT pin FROM {table} WHERE state='approved'"
        ).fetchone()
        if (
            not row
            or evaluator
            != (
                "cache-latency@1" if replay else "laya-direction@1" if laya else VERSION
            )
            or not 0 < len(prompt.strip().encode()) <= 4096
        ):
            raise ValueError("unused approved slot required")
        cfg = json.loads(lab.read(row[0]))
        root = Path(cfg["root"])
        if cfg != contract(root, laya):
            raise ValueError("contract changed")
        lab.db.execute(f"UPDATE {table} SET state='running'")
    result = {"manifest": row[0], "prompt": prompt}
    state = "failed"
    try:
        result["raw"] = direction.execute(
            root, winnow=not laya, laya=laya, replay=replay
        )
        if replay:
            from .replay import summarize

            result["metrics"] = summarize(result["raw"])
        else:
            result["metrics"] = evaluate(result["raw"], laya)
        state = "completed"
    except Exception as exc:
        result["failure"] = str(exc)
    evidence = lab.blob(json.dumps(result, sort_keys=True).encode())
    lab.db.execute(f"UPDATE {table} SET state=?,evidence=?", (state, evidence))
    if state == "failed":
        raise RuntimeError(result["failure"] + "; evidence " + evidence)
    return {"evidence": evidence, **result["metrics"]}
