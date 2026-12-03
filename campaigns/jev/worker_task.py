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


def run_task(state, db, limit, profile, invoke, *, task_id=None, task="rank-key", prediction=None):
    from . import shortlist_patch, product_worker
    if task not in ("rank-key", "shortlist-patch", "jev-cli-arity"):
        raise ValueError("unregistered worker task")
    if task == "shortlist-patch":
        from pathlib import Path
        if shortlist_patch.checksum(Path(shortlist_patch.__file__).read_bytes()) != "c361ad83d13d4f58d512f34ae9a374367530f57674d1bb7c0eabb4b63f010e53":
            raise ValueError("registered evaluator changed")
    if task == "jev-cli-arity":
        from pathlib import Path
        if product_worker.sha(Path(product_worker.__file__).read_bytes()) != "23f2c3fc0b6ab7d0cab741af0b790c0c5af113435988b584ccf9774d28b8cd03":
            raise ValueError("registered product evaluator changed")
        packet = product_worker.packet(prediction)
    else:
        packet = TASK if task == "rank-key" else shortlist_patch.packet()
    if (state / "loop.db").exists():
        raise ValueError("worker requires a separate state directory")
    # Persist an exclusive admission marker before any provider action.
    operation = str(uuid4())
    path = state / "worker.jsonl"
    with path.open("x") as journal:

        def record(value):
            print(json.dumps(value), file=journal, flush=True)

        record(dict(operation=operation, task=task, **profile))
        if not token_usage.reserve(db, operation, limit, profile=profile,task_id=task_id):
            record({"state": "budget exhausted"})
            return {"state": "budget exhausted"}

        def account(receipt):
            return token_usage.observe(
                db, operation, receipt.get("thread"), receipt.get("usage")
            )

        try:
            answer, receipt = invoke(packet, account, profile)
            record({"receipt": receipt})
            if not account(receipt):
                raise ValueError("unknown worker usage")
            if task == "jev-cli-arity":
                try:
                    artifact = product_worker.evaluate(answer, state)
                    if artifact["verdict"] != "passed":
                        raise ValueError("independent acceptance rejected")
                except ValueError as exc:
                    from arc_lab.bounded_loop import WorkerRejected, digest
                    reason = str(exc)
                    if reason not in ("outside registered product source", "invalid Rust argument guard",
                                      "independent acceptance rejected"):
                        raise
                    record(dict(state="failed", reason=reason, task_id=task_id, operation=operation))
                    raise WorkerRejected(operation, receipt["output_sha"], digest(path.read_bytes()), reason) from None
            else:
                artifact = evaluate(answer) if task == "rank-key" else shortlist_patch.evaluate(answer, state)
        except Exception as exc:
            from arc_lab.bounded_loop import WorkerRejected
            if not isinstance(exc, WorkerRejected):
                record({"state": "failed", "reason": type(exc).__name__})
            raise
        result = dict(
            state="completed", artifact=artifact, operation=operation, **profile
        )
        record(result)
        return result


rank_key = run_task
