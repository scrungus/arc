"""Operator-run EXP-09 replay and candidate comparison."""

import json
import math
import statistics
import subprocess
import tarfile
import tempfile
from pathlib import Path

from .core import pack, revision

WORKER = Path(__file__).with_name("dendrite_worker.py")
EVALUATOR = "dendrite-exp09@1"
METRICS = ("connected", "isolated", "shuffled", "monolith")
PROFILES = {
    "smoke": dict(n_steps=15, d_model=16, n_layers=1, n_heads=2,
                  lora_rank=2, interface_dim=8, window_len=4,
                  pretrain_steps=2, probe_n=8, probe_every=4),
    "baseline": dict(n_steps=2500, d_model=96, n_layers=3, n_heads=4,
                     lora_rank=4, interface_dim=64, window_len=8,
                     pretrain_steps=800, probe_n=128, probe_every=300),
}


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def summarize(probes, config):
    expected = (config["n_steps"] - 1) // config["probe_every"] + 1
    if len(probes) != expected or expected < 2:
        raise ValueError("EXP-09 returned an unexpected number of probe checkpoints")
    rows = [row for checkpoint in probes[expected // 2:] for row in checkpoint]
    if any(len(checkpoint) != 3 * config["probe_n"] for checkpoint in probes):
        raise ValueError("EXP-09 returned an incomplete probe checkpoint")
    if any(not math.isfinite(row[key]) or row[key] < 0
           for checkpoint in probes for row in checkpoint for key in METRICS):
        raise ValueError("EXP-09 returned invalid held-out loss")
    means = {key: statistics.mean(row[key] for row in rows) for key in METRICS}
    means["communication_gain"] = means["isolated"] - means["connected"]
    means["message_gain"] = means["shuffled"] - means["connected"]
    return means


def run_revision(lab, repo, commit, python, configs, timeout):
    with tempfile.TemporaryDirectory(prefix="arc-exp09-") as tmp:
        root = Path(tmp)
        source = root / "source"
        source.mkdir()
        archive = root / "source.tar"
        subprocess.run(
            ["git", "-C", str(repo), "archive", "--format=tar", "-o", str(archive),
             commit, "core", "environment", "experiments", "nodes"],
            check=True,
        )
        with tarfile.open(archive) as source_tar:
            for member in source_tar.getmembers():
                if not (member.isfile() or member.isdir()):
                    raise ValueError("EXP-09 source archive contains a nonregular entry")
            source_tar.extractall(source, filter="data")

        rows = []
        for config in configs:
            config_path = root / "config.json"
            config_path.write_text(pack(config))
            output = root / "measurement.json"
            output.unlink(missing_ok=True)
            try:
                process = subprocess.run(
                    [str(python), "-I", str(WORKER), str(source), str(config_path),
                     str(output)],
                    cwd=root,
                    env={"PATH": "/usr/bin:/bin", "HOME": tmp, "OMP_NUM_THREADS": "1",
                         "OPENBLAS_NUM_THREADS": "1", "CUBLAS_WORKSPACE_CONFIG": ":4096:8"},
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout,
                )
            except subprocess.TimeoutExpired as exc:
                log = lab.blob(exc.stdout or b"")
                raise ValueError(f"EXP-09 timed out for {commit}; log {log}") from exc
            log = lab.blob(process.stdout)
            if process.returncode or not output.is_file():
                tail = process.stdout.decode(errors="replace")[-1500:]
                raise ValueError(f"EXP-09 failed for {commit}; log {log}\n{tail}")
            rows.append(record(lab, config, output.read_bytes(), log))
    return rows



def record(lab, config, raw, log):
    measurements = json.loads(raw)
    summary = summarize(measurements.pop("probes"), config)
    return {
        "config": config, "runtime": measurements, "metrics": summary,
        "raw": lab.blob(raw), "log": log,
    }


def compare(baseline, candidate):
    return [
        {
            "seed": before["config"]["seed"],
            "coupling": before["config"]["coupling"],
            "connected_improvement": before["metrics"]["connected"] - after["metrics"]["connected"],
            "communication_gain_change": after["metrics"]["communication_gain"]
            - before["metrics"]["communication_gain"],
            "message_gain_change": after["metrics"]["message_gain"]
            - before["metrics"]["message_gain"],
        }
        for before, after in zip(baseline, candidate, strict=True)
    ]


def inputs(args):
    repo = args.repo.resolve()
    baseline = git(repo, "rev-parse", "--verify", "--end-of-options", args.baseline + "^{commit}")
    candidate = None
    if args.candidate:
        candidate = git(repo, "rev-parse", "--verify", "--end-of-options", args.candidate + "^{commit}")
        if subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor",
                           baseline, candidate]).returncode:
            raise ValueError("candidate must descend from the supplied baseline")
        protected = git(repo, "diff", "--name-only", baseline, candidate, "--",
                        "experiments", "environment")
        if protected:
            raise ValueError("candidate changes the experiment or data generator")
    if args.timeout < 1:
        raise ValueError("timeout must be positive")
    seeds = args.seeds if args.seeds is not None else (
        [0] if args.profile == "smoke" else [0, 1, 2]
    )
    if len(set(seeds)) != len(seeds) or any(not 0 <= seed < 2**32 - 999 for seed in seeds):
        raise ValueError("seeds must be distinct integers from 0 through 4294966296")
    configs = [
        dict(PROFILES[args.profile], seed=seed, coupling=coupling, device=args.device,
             corpus_kind="synthetic", sticky=0.5, n_latent=6, vocab_per_domain=12,
             pred_len=1, lr=0.003, infonce_weight=0.1)
        for coupling in (1.0, 0.0)
        for seed in seeds
    ]
    return repo, baseline, candidate, configs


def evaluate(lab, args):
    repo, baseline, candidate, configs = inputs(args)
    # Keep the virtual environment executable path, even when it is a symlink.
    python = args.python.absolute()
    before = run_revision(lab, repo, baseline, python, configs, args.timeout)
    after = run_revision(lab, repo, candidate, python, configs, args.timeout) if candidate else None
    return save_report(lab, args.profile, baseline, candidate, before, after)


def save_report(lab, profile, baseline, candidate, before, after, execution=None):
    evaluator_source = {
        file.name: lab.blob(file.read_bytes())
        for file in (Path(__file__), WORKER)
    }
    if after is not None and any(a["runtime"] != b["runtime"] for a, b in zip(before, after)):
        raise ValueError("baseline and candidate used different runtimes")
    report = {
        "evaluator": EVALUATOR,
        "arc_revision": revision(),
        "evaluator_source": evaluator_source,
        "profile": profile,
        "execution": execution or {"kind": "local"},
        "baseline_commit": baseline,
        "candidate_commit": candidate,
        "baseline": before,
        "candidate": after,
        "paired_deltas": compare(before, after) if after is not None else [],
        "verdict": "measurement_only" if after is not None else "baseline_recorded",
    }
    return {"evidence": lab.blob(pack(report).encode()), **report}


def promote(lab, args):
    """Advance a dedicated accepted branch after a complete comparison passes."""
    report = json.loads(lab.read(args.evidence))
    if (report.get("evaluator") != EVALUATOR or report.get("profile") != "baseline"
            or report.get("verdict") != "measurement_only"):
        raise ValueError("promotion requires a baseline-profile candidate comparison")
    development = json.loads(lab.read(args.development_evidence))
    comparison_keys = ("evaluator", "profile", "verdict", "baseline_commit",
                       "candidate_commit", "evaluator_source")
    if any(development.get(key) != report.get(key) for key in comparison_keys):
        raise ValueError("development and confirmation must score the same revisions and evaluator")
    development_seeds = {row["config"]["seed"] for row in development["candidate"]}
    confirmation_seeds = {row["config"]["seed"] for row in report["candidate"]}
    if development_seeds & confirmation_seeds:
        raise ValueError("confirmation must use fresh seeds")
    baseline = report["baseline_commit"]
    candidate = report["candidate_commit"]
    if not candidate or candidate == baseline:
        raise ValueError("promotion requires a distinct candidate")
    if not args.branch.startswith("arc/"):
        raise ValueError("use a dedicated arc/ branch")
    for value in (args.min_gain, args.null_tolerance):
        if not math.isfinite(value) or value <= 0:
            raise ValueError("promotion thresholds must be finite and positive")
    full, null = [], []
    for row in report["candidate"]:
        (full if row["config"]["coupling"] == 1.0 else null).append(row)
    seed_sets = [{row["config"]["seed"] for row in rows} for rows in (full, null)]
    if seed_sets[0] != seed_sets[1] or len(seed_sets[0]) < 3:
        raise ValueError("promotion requires at least three paired seeds at both couplings")
    full_deltas = [row for row in report["paired_deltas"] if row["coupling"] == 1.0]
    scores = {
        field: statistics.mean(row[field] for row in full_deltas)
        for field in ("connected_improvement", "communication_gain_change")
    }
    scores["message_gain"] = statistics.mean(row["metrics"]["message_gain"] for row in full)
    scores["null_communication_gain"] = statistics.mean(
        row["metrics"]["communication_gain"] for row in null
    )
    scores["null_message_gain"] = statistics.mean(row["metrics"]["message_gain"] for row in null)
    if (any(scores[key] < args.min_gain for key in
            ("connected_improvement", "communication_gain_change", "message_gain"))
            or any(abs(scores[key]) > args.null_tolerance for key in
                   ("null_communication_gain", "null_message_gain"))):
        raise ValueError(f"candidate failed the EXP-09 promotion policy: {pack(scores)}")

    repo = args.repo.resolve()
    ref = "refs/heads/" + args.branch
    git(repo, "check-ref-format", ref)
    checked_out = git(repo, "worktree", "list", "--porcelain").splitlines()
    if f"branch {ref}" in checked_out:
        raise ValueError("the accepted branch must not be checked out in a worktree")
    decision = {
        "evidence": args.evidence, "development_evidence": args.development_evidence,
        "ref": ref, "baseline_commit": baseline,
        "candidate_commit": candidate, "min_gain": args.min_gain,
        "null_tolerance": args.null_tolerance, "scores": scores,
    }
    decision_digest = lab.blob(pack(decision).encode())
    git(repo, "update-ref", "-m", f"ARC EXP-09 {decision_digest}", ref, candidate, baseline)
    return {"decision": decision_digest, **decision}
