"""Operator-selected Codex roles, validated using only the local bundled catalog."""

import json
import re
import subprocess
import tempfile
import os
from pathlib import Path

ROLES = ("mastermind", "worker")


def selection(role, model=None, effort=None):
    if role not in ROLES:
        raise ValueError("invalid Codex role")
    if (model is None) != (effort is None):
        raise ValueError("configure both model and effort for a role")
    if model is not None and (
        not isinstance(model, str)
        or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}", model)
        or effort
        not in ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")
    ):
        raise ValueError("invalid role model or effort")
    return dict(role=role, requested_model=model, requested_effort=effort)


def profiles(path, *, backend_names=None):
    config = json.loads(Path(path).read_text()) if path else {}
    if not isinstance(config, dict) or set(config) - set(ROLES):
        raise ValueError("unknown role or invalid role config")
    codex_config = {}
    result = {}
    for role in ROLES:
        value = config.get(role, {})
        if backend_names and backend_names[role] not in ("codex", "codex-snapshot"):
            if (not isinstance(value, dict) or set(value) - {"model", "effort"} or
                    any(not isinstance(v, str) or not 0 < len(v) <= 128 for v in value.values())):
                raise ValueError("invalid role selection")
            result[role] = dict(role=role, requested_model=value.get("model"),
                                requested_effort=value.get("effort"))
            continue
        if role in config:
            codex_config[role] = value
        if not isinstance(value, dict) or (
            role in config and set(value) != {"model", "effort"}
        ):
            raise ValueError("role must specify model and effort")
        result[role] = selection(role, value.get("model"), value.get("effort"))
        if role in config and result[role]["requested_model"] is None:
            raise ValueError("empty model override")
    if codex_config:
        with tempfile.TemporaryDirectory() as home:
            proc = subprocess.run(
                ["codex", "debug", "models", "--bundled"],
                capture_output=True,
                check=True,
                timeout=10,
                env={"PATH": os.environ["PATH"], "HOME": home, "CODEX_HOME": home},
            )
        catalog = {
            m["slug"]: {v["effort"] for v in m["supported_reasoning_levels"]}
            for m in json.loads(proc.stdout)["models"]
        }
        for role in codex_config:
            if config[role]["effort"] not in catalog.get(config[role]["model"], set()):
                raise ValueError(f"unsupported bundled model/effort for {role}")
    return result


def cli_args(profile):
    if not profile["requested_model"]:
        return []
    return [
        "--model",
        profile["requested_model"],
        "-c",
        "model_reasoning_effort=" + json.dumps(profile["requested_effort"]),
    ]
