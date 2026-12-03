"""Credential-free scorer-overlay rehearsal on a disposable accepted Git ref."""
import hashlib
import json
import os
from pathlib import Path
import tempfile

from campaigns.jev import accepted_arity, accepted_scorer, product_worker, task_catalog


def main():
    catalog = Path("campaigns/jev/scorer-catalog.json")
    tasks = task_catalog.load(catalog, os.environ["SCORER_CATALOG_PIN"])
    spec = tasks["job-scorer-admission-v2"]
    packet = task_catalog.packet(spec, "The whitespace-only edit should fail behavior checks.")
    pin = accepted_scorer.verify(spec)
    with tempfile.TemporaryDirectory() as scratch:
        store, _, _ = accepted_arity.prepare(scratch, os.environ["ARC_JEV_PRODUCT_REPO"],
                      "review", "wrong-behavior", packet, grader_pin=pin)
        assert packet["revision"] == product_worker.REV != spec["revision"]
        baseline = packet["source"].encode()
        answer = dict(path=product_worker.PATH, base_sha256=hashlib.sha256(baseline).hexdigest(),
                      source=baseline.decode() + "\n")
        files = product_worker.sources()
        files[product_worker.PATH] = answer["source"].encode()
        product_worker.check(files, product_worker.vendor_files(), script=product_worker.CHECK.split("q='")[0])
        artifact = accepted_scorer.evaluate(store, "wrong-behavior", answer, spec)
        assert artifact["progression"] == "rejected"
        proof = json.loads(store.db.execute("SELECT proof FROM scorer_verdicts WHERE receipt=?",
                                            (artifact["receipt"],)).fetchone()[0])
        assert proof["commit"] == artifact["candidate"]
        assert proof["admission"] == proof["disconnect"] == "failed"
        assert store.tip() == product_worker.REV
        print("Compiled wrong behavior rejected; tip preserved;", artifact["receipt"])


if __name__ == "__main__":
    main()
