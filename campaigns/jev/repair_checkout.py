"""Read-only Git input for a historical scorer repair. Never creates an accepted ref."""
import io
import os
import subprocess
import tarfile

from arc_lab import tree_artifact
from . import accepted_arity, accepted_scorer, product_worker

REVISION = "2b869b2706cd8fd1e3f6491aa1729fd5a8ed5c1b"


def archive(entries):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as dest:
        for name, value in entries.items():
            member = tarfile.TarInfo(name)
            if value is None:
                member.type = tarfile.DIRTYPE
                member.mode = 0o755
                dest.addfile(member)
            else:
                executable, data = value
                member.mode = 0o755 if executable else 0o644
                member.size = len(data)
                dest.addfile(member, io.BytesIO(data))
    return buf.getvalue()


def prepare(spec, binding, packet):
    accepted_scorer.verify(spec)
    path = product_worker.PATH
    if (spec["revision"] != REVISION or packet["revision"] != REVISION or
            spec["id"] != binding["original_task"] or spec["evaluator_sha256"] != binding["evaluator_sha256"]
            or packet["path"] != path):
        raise ValueError("historical repair checkout binding mismatch")
    raw = subprocess.check_output(["git", "-C", os.environ["ARC_JEV_PRODUCT_REPO"],
                                   "archive", "--format=tar", REVISION], timeout=10)
    entries = tree_artifact.inspect(raw)
    mode, original = entries[path]
    seed = packet["source"].encode()
    if (product_worker.sha(original) != binding["original_base_sha256"] or
            product_worker.sha(seed) != binding["rejected_source_sha256"] or
            packet["base_sha256"] != binding["rejected_source_sha256"]):
        raise ValueError("historical repair checkout source mismatch")
    entries[path] = mode, seed
    tree = archive(entries)
    tree_artifact.inspect(tree)
    vendor = archive({k: (False, v) for k, v in product_worker.vendor_files().items()})
    packet.update(environment_revision=accepted_arity.profiles()[1],
                  worker_check="Use the no-argument cargo_check tool up to twice before submission.")
    return tree, vendor
