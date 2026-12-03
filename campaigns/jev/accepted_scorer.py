"""Grade the committed candidate tree with the operator-installed scorer-v2 gates."""
import json
from pathlib import Path
import subprocess
import tempfile

from . import product_worker as product

ID = "scorer-admission@2"
DRIVER = "4034f769a874135c20bb58b011f14f721bce4e6c18dcff60d1c331487cc9fca3"
GATE = "a745c385441df61c9edf90e75610af7a1e8a622151a02c1b85d9f970b8a046cd"
DISCONNECT = "806fe87f84715f3a38d4e1e9cf142287e9dc939ff52d362e42343c630123115b"
CARGO = """cargo --config 'source.crates-io.replace-with="vendor"' --config 'source.vendor.directory="/tmp/vendor"'"""
CHECK = f"""set -eu
cd /tmp
tar -xf -
cd src
export HOME=/tmp CARGO_HOME=/tmp/cargo
{CARGO} test --offline --locked --test scorer_admission -q
{CARGO} test --offline --locked --lib -q
"""


def verify(spec):
    folder = Path(__file__).parent
    if (spec["evaluator"] != ID or spec["evaluator_sha256"] != DRIVER
            or spec["allowed_paths"] != [product.PATH]):
        raise ValueError("unregistered scorer contract")
    for name, pin in (("scorer_worker.py", DRIVER), ("scorer_admission.rs", GATE),
                      ("disconnect_gate.py", DISCONNECT)):
        if product.sha((folder / name).read_bytes()) != pin:
            raise ValueError("scorer gate changed")
    return product.sha(Path(__file__).read_bytes())


def evaluate(store, job, answer, spec):
    pin = verify(spec)
    entry = store.job(job)
    old = store.git("show", entry["base"] + ":" + product.PATH)
    if (json.loads(entry["policy"])[1] != pin or set(answer) != {"path", "base_sha256", "source"}
            or answer["path"] != product.PATH or answer["base_sha256"] != product.sha(old)
            or not isinstance(answer["source"], str)):
        raise ValueError("scorer candidate binding mismatch")
    new = answer["source"].encode()
    if new == old or not 1 <= len(new) <= 32768:
        raise ValueError("invalid scorer edit")
    from . import scorer_worker
    vendor = product.vendor_files()

    def grade(commit, expected):
        if verify(spec) != expected:
            raise ValueError("scorer evaluator changed")
        files = {p: store.git("cat-file", "blob", oid) for p, (_, oid) in store.files(commit).items()}
        target = "tests/scorer_admission.rs"
        if target in files:
            raise ValueError("grader path occupied")
        files[target] = Path(scorer_worker.__file__).with_name("scorer_admission.rs").read_bytes()
        try:
            product.check(files, vendor, script=CHECK)
            admission = "passed"
        except subprocess.CalledProcessError:
            admission = "failed"
        with tempfile.TemporaryDirectory() as directory:
            disconnect = scorer_worker.disconnect_check(files, Path(directory))
        proof = dict(commit=commit, grader=expected, admission=admission, disconnect=disconnect,
                     image=product.IMAGE, dependencies=product.VENDOR)
        receipt = product.sha(json.dumps(proof, sort_keys=True).encode())
        with store.db:
            store.db.execute("CREATE TABLE IF NOT EXISTS scorer_verdicts (receipt TEXT PRIMARY KEY, proof TEXT NOT NULL)")
            store.db.execute("INSERT OR IGNORE INTO scorer_verdicts VALUES (?,?)",
                             (receipt, json.dumps(proof, sort_keys=True)))
        return admission == disconnect == "passed", receipt

    row = store.finish(job, {product.PATH: new}, grade)
    return dict(cases=2, verdict="passed" if row["state"] == "accepted" else "failed", progression=row["state"],
                base=row["base"], parent=row["parent"], candidate=row["candidate"], receipt=row["receipt"],
                original_grade=row.get("original_grade"), patch_sha256=product.sha(row["patch"].encode()),
                evaluator=ID, evaluator_sha256=pin)
