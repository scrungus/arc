"""Offline operator probe. Run with a verified controller copy on PYTHONPATH."""
import argparse
import io
import os
from pathlib import Path
import re
import subprocess
import tarfile

from campaigns.jev import product_worker as product, task_catalog


def verify(catalog, catalog_pin, approved_revision):
    tasks = task_catalog.load(catalog, catalog_pin)
    revisions = {task["revision"] for task in tasks.values()}
    if revisions != {approved_revision}:
        raise ValueError("catalog differs from approved product baseline")
    repository = os.environ["ARC_JEV_PRODUCT_REPO"]
    args = ["git", "-C", repository]
    entries = subprocess.check_output(args + ["ls-tree", "-rz", approved_revision])
    tracked = set()
    for entry in entries.split(b"\0"):
        if entry:
            metadata, path = entry.split(b"\t", 1)
            if metadata.split()[0] not in (b"100644", b"100755"):
                raise ValueError("unsupported tracked file type")
            tracked.add(os.fsdecode(path))
    raw = subprocess.check_output(args + ["archive", "--format=tar", approved_revision])
    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
        files = {member.name: archive.extractfile(member).read()
                 for member in archive if member.isfile()}
    if set(files) != tracked or not {"Cargo.lock", "Cargo.toml"} <= tracked:
        raise ValueError("incomplete product checkout")
    if any(task["evaluator"] == "scorer-admission@2" for task in tasks.values()):
        from campaigns.jev import scorer_worker
        grader = Path(scorer_worker.__file__).with_name("scorer_admission.rs")
        if product.sha(grader.read_bytes()) != scorer_worker.GATE:
            raise ValueError("scorer gate unavailable or changed")
        if any(product.sha(data) == scorer_worker.GATE for data in files.values()):
            raise ValueError("protected gate present in worker snapshot")
    cargo = """cargo --config 'source.crates-io.replace-with="vendor"' --config 'source.vendor.directory="/tmp/vendor"'"""
    script = f"""set -eu
cd /tmp
tar -xf -
cd src
export HOME=/tmp CARGO_HOME=/tmp/cargo
{cargo} build --offline --locked -q
{cargo} test --offline --locked -q
"""
    output = product.check(files, product.vendor_files(), script=script)
    counts = re.findall(r"^test result: ok\. (\d+) passed; 0 failed;", output, re.M)
    passed = sum(map(int, counts))
    if not passed:
        raise ValueError("no passing product development test")
    print(f"revision={approved_revision} files={len(files)} dev_tests_passed={passed}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalog", type=Path)
    parser.add_argument("catalog_pin")
    parser.add_argument("approved_revision")
    options = parser.parse_args()
    verify(options.catalog, options.catalog_pin, options.approved_revision)
