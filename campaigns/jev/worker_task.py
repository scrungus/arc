"""A model authors one portable ranking-key expression. No generated code executes."""

import ast
import itertools
import json
from uuid import uuid4
from arc_lab import token_usage

TASK = {
    "task": "Author a Python tuple expression for sorting (score, doc_id) by descending score then ascending numeric doc_id. Return only JSON with one string field expression. Use only the names score and doc_id, unary minus, and a two-element tuple."
}


def evaluate(answer):
    if (
        not isinstance(answer, dict)
        or set(answer) != {"expression"}
        or not isinstance(answer["expression"], str)
        or len(answer["expression"]) > 128
    ):
        raise ValueError("invalid expression artifact")
    tree = ast.parse(answer["expression"], mode="eval").body

    def key(row):
        def field(node):
            if isinstance(node, ast.Name) and node.id in row:
                return row[node.id]
            if (
                isinstance(node, ast.UnaryOp)
                and isinstance(node.op, ast.USub)
                and isinstance(node.operand, ast.Name)
            ):
                return -field(node.operand)
            raise ValueError("unsupported expression")

        if not isinstance(tree, ast.Tuple) or len(tree.elts) != 2:
            raise ValueError("expected a pair")
        return tuple(field(node) for node in tree.elts)

    rows = [
        dict(score=s, doc_id=i) for s, i in itertools.product((-1, 0, 1), (1, 10, 20))
    ]
    if sorted(reversed(rows), key=key) != sorted(
        rows, key=lambda r: (-r["score"], r["doc_id"])
    ):
        raise ValueError("ranking-key evaluator failed")
    return {
        "expression": answer["expression"],
        "evaluator": "rank-key@1",
        "cases": len(rows),
    }


def rank_key(state, db, limit, profile, invoke, *, task_id=None):
    if (state / "loop.db").exists():
        raise ValueError("worker requires a separate state directory")
    # Persist an exclusive admission marker before any provider action.
    operation = str(uuid4())
    path = state / "worker.jsonl"
    with path.open("x") as journal:

        def record(value):
            print(json.dumps(value), file=journal, flush=True)

        record(dict(operation=operation, task="rank-key", **profile))
        if not token_usage.reserve(db, operation, limit, profile=profile,task_id=task_id):
            record({"state": "budget exhausted"})
            return {"state": "budget exhausted"}

        def account(receipt):
            return token_usage.observe(
                db, operation, receipt.get("thread"), receipt.get("usage")
            )

        try:
            answer, receipt = invoke(TASK, account, profile)
            record({"receipt": receipt})
            if not account(receipt):
                raise ValueError("unknown worker usage")
            artifact = evaluate(answer)
        except Exception as exc:
            record({"state": "failed", "reason": type(exc).__name__})
            raise
        result = dict(
            state="completed", artifact=artifact, operation=operation, **profile
        )
        record(result)
        return result
