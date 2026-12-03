"""Fixed async accepted-source actions. No model-controlled repository or command."""
import os
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from arc_lab.accepted_tip import AcceptedTip
from . import accepted_arity, product_worker

OBJECTIVES = {
    "arity-primary": "Implement the CLI argument-count guard.",
    "arity-alternative": "Implement an alternative CLI argument-count guard with a distinct usage message.",
    "crate-lint": "Prefix the CLI crate with #![forbid(unsafe_code)] and preserve its observable behavior.",
    "resolve-arity": "Resolve the retained arity conflict against the current accepted source.",
}
CATALOG = {k:dict(id=k, objective=v, evaluator="accepted-rust@1") for k,v in OBJECTIVES.items()}


class Progression:
    def __init__(self, directory, campaign):
        self.directory = Path(directory).resolve()
        self.repository = Path(os.environ["ARC_JEV_PRODUCT_REPO"]).resolve(strict=True)
        self.campaign = campaign

    def store(self):
        return AcceptedTip(self.directory / self.campaign, self.repository, product_worker.REV)

    def conflicts(self):
        path = self.directory / self.campaign / "progress.sqlite"
        if not path.exists():
            return []
        policy = json.dumps([[product_worker.PATH], accepted_arity.evaluator_pin(False)])
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as db:
            rows = db.execute("""SELECT a.id,a.base,a.parent,a.patch FROM jobs a
                WHERE a.state='conflict' AND a.policy=? AND NOT EXISTS
                (SELECT 1 FROM jobs b WHERE b.resolves=a.id AND b.state NOT IN ('rejected','unlaunched'))
                ORDER BY a.rowid LIMIT 2""",(policy,))
            return [dict(journal_job=k,base=b,parent=p,patch_sha256=product_worker.sha(v.encode()))
                    for k,b,p,v in rows]

    def unlaunched(self, job):
        store=self.store()
        try:
            with store.db:
                store.db.execute("UPDATE jobs SET state='unlaunched' WHERE id=? AND state='admitted'",(job,))
        finally:
            store.db.close()

    def prepare(self, name, decision, prediction, conflict):
        packet = product_worker.packet(prediction)
        packet.update(task=OBJECTIVES[name], decision_id=decision, action=name)
        store, seed, vendor = accepted_arity.prepare(self.directory,self.repository,self.campaign,
                                                     decision,packet,resolves=conflict,forbid_unsafe=name=="crate-lint")
        store.db.close()
        return packet,(seed,vendor)

    def grade(self, name, packet, answer):
        store=self.store()
        try:
            return accepted_arity.evaluate(store,packet["decision_id"],answer,forbid_unsafe=name=="crate-lint")
        finally:
            store.db.close()
