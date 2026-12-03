"""Operator-enabled serial accepted-source path for the registered CLI arity task."""
import io
import json
from pathlib import Path
import tarfile
import tempfile
import subprocess

from arc_lab.accepted_tip import AcceptedTip
from arc_lab import worker_environment as environment
from . import product_worker as product

PIN = "7c2d603c6249931779b99ffa3803cfccac26b0f680e142863c52b1207c1ae748"


def profiles():
    base = dict(version=1, image=product.IMAGE, dependencies=product.VENDOR,
                compile_check="cargo check --offline --locked", worker_path=product.PATH,
                network="offline-compiler", staging="bounded-tracked-tree-v1")
    runner = Path(__file__).resolve().parents[2] / "runner"
    feedback = dict(base, version=2, tool="arc/cargo_check", max_checks=2,
                    timeout_seconds=35, diagnostics="rustc-code-and-registered-line",
                    implementation={p:product.sha((runner/p).read_bytes()) for p in
                                    ("cargo-feedback/main.go","snapshot-handoff","preflight")})
    return environment.digest(base), environment.digest(feedback)


def evaluator_pin(forbid_unsafe):
    return environment.digest(dict(driver=product.sha(Path(__file__).read_bytes()),oracle=PIN,
        image=product.IMAGE,vendor=product.VENDOR,policy="crate-lint" if forbid_unsafe else "arity"))


def prepare(directory, repository, campaign, job, packet, resolves=None, forbid_unsafe=False, grader_pin=None, path=product.PATH):
    if not job or product.sha(Path(product.__file__).read_bytes()) != PIN:
        raise ValueError("missing admission or changed evaluator")
    store = AcceptedTip(Path(directory) / campaign, repository, product.REV)
    baseline, feedback = profiles()
    existing = store.db.execute("SELECT 1 FROM sqlite_master WHERE name='worker_environment'").fetchone()
    origin = store.db.execute("SELECT origin FROM worker_environment").fetchone()[0] if existing else feedback
    if origin not in (baseline, feedback):
        raise ValueError("unsupported environment origin")
    environment.initialize(store.db, origin)
    environment_pin = environment.bind(store.db,job)
    if environment_pin not in (baseline, feedback):
        raise ValueError("approved environment is unsupported by this launcher")
    if environment_pin == feedback:
        packet["worker_check"] = "Use the no-argument cargo_check tool up to twice before submission. It reports rustc error codes and source lines."
    grader_pin = grader_pin or evaluator_pin(forbid_unsafe)
    if path not in ("src/main.rs", "src/lib.rs"):
        raise ValueError("unregistered Rust path")
    row = store.admit(job, [path], grader_pin, resolves=resolves)
    if resolves:
        conflict = store.job(resolves)
        prior_blob = json.loads(conflict["patch"])[product.PATH]
        packet["conflict"] = dict(original_base=conflict["base"], observed_tip=conflict["parent"],
            rejected_source=store.git("cat-file","blob",prior_blob).decode(),
            instructions="Compare this retained candidate with the current source. Submit a new scoped resolution.")
    if row["state"] != "admitted":
        raise ValueError("existing accepted-tip job requires reconciliation")
    with tempfile.TemporaryDirectory() as tmp:
        tree = Path(tmp) / "snapshot"
        store.checkout(job, tree)
        source = (tree/path).read_bytes()
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as archive:
            archive.add(tree, arcname=".")
        packet.update(environment_revision=environment_pin, pre_submission_check="offline locked cargo check", source=source.decode(), base_sha256=product.sha(source), revision=row["base"],
                      instructions=f"Return JSON with path,base_sha256,source (complete replacement for {path}). "+packet.get("instructions", packet["task"]))
        dependencies = io.BytesIO()
        with tarfile.open(fileobj=dependencies, mode="w") as archive:
            for name, data in product.vendor_files().items():
                member = tarfile.TarInfo(name)
                member.size = len(data)
                archive.addfile(member, io.BytesIO(data))
        return store, buf.getvalue(), dependencies.getvalue()


def evaluate(store, job, answer, *, forbid_unsafe=False):
    entry = store.job(job)
    old = store.git("show", entry["base"]+":"+product.PATH)
    if answer.get("path") != product.PATH or answer.get("base_sha256") != product.sha(old):
        raise ValueError("outside registered product source")
    def separate_guard(source):
        if source.count(product.ANCHOR) != 1:
            raise ValueError("invalid Rust argument guard")
        prefix, body = source.split(product.ANCHOR)
        line, _, rest = body.partition("\n")
        if product.GUARD.fullmatch(line.strip()):
            return prefix, rest, line.strip()
        return prefix, body, None
    previous = separate_guard(old.decode())
    proposed = separate_guard(answer["source"])
    if forbid_unsafe:
        if old.startswith(b"#![forbid(unsafe_code)]") or answer["source"] != "#![forbid(unsafe_code)]\n"+old.decode():
            raise ValueError("invalid crate lint")
    elif not proposed[2] or proposed[:2] != previous[:2]:
        raise ValueError("invalid Rust argument guard")
    vendor = product.vendor_files()
    def grade(commit, pin):
        files = {p:store.git("cat-file","blob",oid) for p,(_,oid) in store.files(commit).items()}
        try:
            output = product.check(files,vendor)
            needs_arity = not forbid_unsafe or separate_guard(files[product.PATH].decode())[2] is not None
            passed = output == "surplus_rejected_before_open" or (not needs_arity and output == "surplus_accepted")
        except subprocess.CalledProcessError as exc:
            output = "failed-exit-"+str(exc.returncode)
            passed = False
        receipt = dict(candidate=commit, evaluator=pin, image=product.IMAGE, vendor=product.VENDOR,
                       passed=passed, outcome=output)
        return passed, product.sha(json.dumps(receipt,sort_keys=True).encode())
    row = store.finish(job,{product.PATH:answer["source"].encode()},grade)
    return dict(verdict="passed" if row["state"]=="accepted" else "failed", progression=row["state"],
                base=row["base"], parent=row["parent"], original_grade=row.get("original_grade"), candidate=row["candidate"], receipt=row["receipt"],
                patch_sha256=product.sha(row["patch"].encode()), evaluator="jev-cli-arity@1",
                evaluator_sha256=json.loads(entry["policy"])[1],cases=3)
