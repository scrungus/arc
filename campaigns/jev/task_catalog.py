"""Load an operator-pinned data catalog. Manifest fields cannot name executables."""
import hashlib
import json
from pathlib import Path
import re
from . import field_worker, product_worker

FIELD = "jev-nonblank-field@1"
ARITY = "jev-cli-arity@1"
ARITY_OBJECTIVE = "Reject surplus database arguments before opening the database and preserve valid CLI invocations."
PINS = {"field_worker.py": "0532f7dda65bb8e03fd8cb1998c1b996236ba18ff5eafe3fe3303e805f215482", "product_worker.py": "7c2d603c6249931779b99ffa3803cfccac26b0f680e142863c52b1207c1ae748"}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def load(path, pin):
    data = path.read_bytes()
    if len(data) > 32768 or sha(data) != pin:
        raise ValueError("worker catalog digest mismatch")
    for name, digest in PINS.items():
        if sha(Path(__file__).with_name(name).read_bytes()) != digest:
            raise ValueError("registered evaluator changed")
    catalog = json.loads(data)
    if not isinstance(catalog, dict) or set(catalog) != {"version","tasks"} or type(catalog["version"]) is not int or catalog["version"] != 1:
        raise ValueError("invalid worker catalog")
    tasks = catalog["tasks"]
    if not isinstance(tasks, list) or not 1 <= len(tasks) <= 8:
        raise ValueError("invalid task count")
    result = {}
    for task in tasks:
        common = {"id", "objective", "repository", "revision", "allowed_paths", "evaluator", "evaluator_sha256"}
        if not isinstance(task, dict) or not common.issubset(task):
            raise ValueError("invalid task manifest")
        family = task["evaluator"]
        if family == FIELD and set(task) == common | {"field"} and task["field"] in field_worker.FIELDS:
            path, evaluator = field_worker.PATH, "field_worker.py"
            objective = f'Reject whitespace-only {task["field"]} values on upsert while preserving nonblank inputs.'
        elif family == ARITY and set(task) == common:
            path, evaluator, objective = product_worker.PATH, "product_worker.py", ARITY_OBJECTIVE
        else:
            raise ValueError("unregistered evaluator or parameters")
        if (not isinstance(task["id"], str) or not re.fullmatch(r"job-[a-z0-9-]{1,40}", task["id"])
                or task["id"] in result or task["repository"] != "scrungus/jev-engine"
                or task["revision"] != product_worker.REV or task["allowed_paths"] != [path]
                or task["evaluator_sha256"] != PINS[evaluator] or task["objective"] != objective
                or any(t["objective"] == objective for t in result.values())):
            raise ValueError("unregistered scope or duplicate task")
        result[task["id"]] = task
    return result


def packet(task, prediction):
    if task["evaluator"] == FIELD:
        return field_worker.packet(task, prediction)
    if task["evaluator"] == ARITY:
        return product_worker.packet(prediction)
    raise ValueError("unregistered evaluator")


def evaluate(answer, state, task):
    if task["evaluator"] == FIELD:
        return field_worker.evaluate(answer, state, task)
    if task["evaluator"] == ARITY:
        return product_worker.evaluate(answer, state)
    raise ValueError("unregistered evaluator")
