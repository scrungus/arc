"""Operator-approved CPU fixture profile and three-input submission."""

import hashlib
import json
import re
import shutil
import sys

from .core import EVAL, METHODS, pack
from .executor import evaluate


def catalog():
    gate = hashlib.sha256(EVAL.read_bytes()).hexdigest()
    return {
        name + "@1": {"task": name, "gate": gate, "seeds": [19, 47, 83]}
        for name in ("count", "lookup", "signal")
    }


def table(lab):
    lab.db.execute("""CREATE TABLE IF NOT EXISTS execution_profiles (
        name TEXT PRIMARY KEY, evaluators TEXT NOT NULL, allowance INTEGER NOT NULL,
        consumed INTEGER NOT NULL DEFAULT 0)""")


def approve_version(lab, path, expected):
    with path.open("rb") as stream:
        raw = stream.read(4097)
    if len(raw) > 4096 or hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("reviewed proposal digest required")
    proposal = json.loads(raw)
    if isinstance(proposal, dict) and proposal.get("kind") == "planning-observer-v1":
        from .planning_observer import approve
        return approve(lab, path, raw, proposal)
    if not isinstance(proposal, dict) or set(proposal) != {
        "version",
        "parent",
        "seeds",
    }:
        raise ValueError("only a development-seed revision is supported")
    version, parent, seeds = (proposal[k] for k in ("version", "parent", "seeds"))
    if not isinstance(version, str) or not re.fullmatch(
        r"(count|lookup|signal)@[1-9][0-9]{0,5}", version
    ):
        raise ValueError("invalid evaluator version")
    if (
        not isinstance(seeds, list)
        or not 2 <= len(seeds) <= 8
        or not all(type(x) is int and 0 <= x < 2**31 for x in seeds)
        or len(set(seeds)) != len(seeds)
    ):
        raise ValueError("expected 2–8 distinct development seeds")
    table(lab)
    with lab.tx():
        row = lab.db.execute(
            "SELECT evaluators FROM execution_profiles WHERE name='cpu'"
        ).fetchone()
        if not row:
            raise ValueError("CPU setup required")
        versions = json.loads(row[0])
        if (
            parent not in versions
            or version in versions
            or version.split("@")[0] != versions[parent]["task"]
        ):
            raise ValueError("expected new version in parent evaluator family")
        lab.blob(raw)
        versions[version] = {
            **versions[parent],
            "seeds": seeds,
            "parent": parent,
            "proposal_sha256": expected,
        }
        lab.db.execute(
            "UPDATE execution_profiles SET evaluators=? WHERE name='cpu'",
            (pack(versions),),
        )
    return version


def setup(lab, name, allowance):
    if name != "cpu":
        raise ValueError("only the trusted CPU fixture adapter is installed")
    if not 1 <= allowance <= 100:
        raise ValueError("operator job allowance must be 1–100")
    if sys.platform != "linux" or not shutil.which("git"):
        raise ValueError("CPU profile requires Linux and Git")
    # Exercise the actual sandbox and evaluator before recording approval.
    evaluate(EVAL, {"task": "count", "candidate": "index", "seeds": [0]}, 4)
    table(lab)
    with lab.tx():
        body = json.dumps(catalog(), sort_keys=True)
        lab.db.execute(
            "INSERT OR IGNORE INTO execution_profiles(name,evaluators,allowance) VALUES(?,?,?)",
            (name, body, allowance),
        )
        row = lab.db.execute(
            "SELECT evaluators,allowance,consumed FROM execution_profiles WHERE name=?",
            (name,),
        ).fetchone()
        if (
            any(json.loads(row[0]).get(k) != v for k, v in catalog().items())
            or row[1] != allowance
        ):
            raise ValueError("existing profile differs from proposed setup")
    return {
        "environment": name,
        "evaluators": list(json.loads(row[0])),
        "remaining_jobs": allowance - row[2],
    }


def job(lab, prompt, environment, evaluator):
    brief = prompt.encode()
    if not prompt.strip() or len(brief) > 65536:
        raise ValueError("prompt must contain 1–65536 bytes")
    table(lab)
    with lab.tx():
        row = lab.db.execute(
            "SELECT evaluators FROM execution_profiles WHERE name=?", (environment,)
        ).fetchone()
        if not row:
            raise ValueError("environment needs operator setup")
        version = json.loads(row[0]).get(evaluator)
        if (
            not version
            or version["gate"] != hashlib.sha256(EVAL.read_bytes()).hexdigest()
        ):
            raise ValueError("unknown or changed evaluator")
        if not lab.db.execute(
            "UPDATE execution_profiles SET consumed=consumed+1 WHERE name=? AND consumed<allowance",
            (environment,),
        ).rowcount:
            raise ValueError("operator job allowance exhausted")
    # Charge before dispatch. Interrupted launches cannot overspend the allowance.
    c = lab.create(brief, version["task"])
    lab.configure(
        c,
        version["task"],
        len(METHODS),
        "local",
        candidates=list(METHODS),
        evaluator_contract={"version": evaluator, **version},
    )
    if lab.manifest(c)["evaluator"] != version["gate"]:
        raise ValueError("evaluator changed during setup")
    with lab.tx():
        lab.event(
            c,
            "job_contract",
            {"environment": environment, "evaluator": evaluator, **version},
        )
    lab.action(c, "approve", lab.verify(c))
    return lab.run(c)
