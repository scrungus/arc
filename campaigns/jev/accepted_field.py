"""Apply the registered field grammar and grade the complete proposed tree."""
import json
from . import field_worker as field, product_worker as product


def evaluate(store, job, answer, spec):
    entry = store.job(job)
    path = field.PATH
    old = store.git("show", entry["base"] + ":" + path)
    name = spec["field"]
    choices = [f'filter(|s| !s.is_empty() && (k != "{name}" || !s.{method}().is_empty()))'
               for method in ("trim", "trim_start", "trim_end")]
    if (answer["path"] != path or answer["base_sha256"] != product.sha(old)
            or old.count(field.ANCHOR.encode()) != 1 or answer["source"] not in
            [old.decode().replace(field.ANCHOR, choice) for choice in choices]):
        raise ValueError("outside registered field grammar")
    vendor = product.vendor_files()
    def measure(commit):
        files = {p: store.git("cat-file", "blob", oid) for p, (_, oid) in store.files(commit).items()}
        for case, value in (("blank", " \t "), ("padded", " ok "), ("normal", "ok")):
            request = dict(scope="fixture", op="upsert", id="doc", text="sample")
            request[name] = value
            target = "fixture-" + case + ".json"
            if target in files:
                raise ValueError("grader input path occupied")
            files[target] = json.dumps(request).encode()
        results = product.check(files, vendor, script=field.CHECK).splitlines()
        return results

    if measure(entry["base"]) != ["blank:accepted", "padded:accepted", "normal:accepted"]:
        raise ValueError("registered baseline failure not reproduced")

    def grade(commit, pin):
        results = measure(commit)
        return (results == ["blank:rejected", "padded:accepted", "normal:accepted"],
                product.sha(json.dumps([commit, pin, results]).encode()))
    row = store.finish(job, {path: answer["source"].encode()}, grade)
    return dict(cases=3, verdict="passed" if row["state"] == "accepted" else "failed", progression=row["state"],
                base=row["base"], parent=row["parent"], candidate=row["candidate"], receipt=row["receipt"],
                original_grade=row.get("original_grade"), patch_sha256=product.sha(row["patch"].encode()),
                evaluator=spec["evaluator"], evaluator_sha256=json.loads(entry["policy"])[1])
