"""Review an existing proposal. Approval runs the registered offline smoke locally."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess

from arc_lab import worker_environment as environment, bootstrap
from . import accepted_arity

ROOT = Path(__file__).resolve().parents[2]
ACTION = "propose-cargo-feedback"
FIXTURE_BASE = "10488db2b19718a0dfec9dce76d3af72c3a6d029"


def active(db):
    return db.execute("SELECT active FROM worker_environment WHERE singleton=1").fetchone()[0]


def connect(base, directory):
    # Look up the campaign through a read-only existing ledger. Never create a store here.
    with closing(sqlite3.connect((Path(base).resolve()/"codex-campaign.sqlite3").as_uri()+"?mode=ro",uri=True)) as ledger:
        campaign = ledger.execute("SELECT campaign_id FROM campaign_scope WHERE singleton=1").fetchone()[0]
        saved = ledger.execute("SELECT directory FROM accepted_source_store WHERE singleton=1").fetchone()
    directory = Path(directory).resolve()
    if not saved or Path(saved[0]) != directory:
        raise ValueError("wrong campaign source store")
    return sqlite3.connect((directory/campaign/"progress.sqlite").as_uri()+"?mode=rw",uri=True)


def offer(db):
    prior, candidate = accepted_arity.profiles()
    if active(db) != prior:
        return None
    return dict(current=prior, proposed=candidate, action=ACTION,
                objective="Request operator review of the registered two-check offline Cargo feedback profile.")


def propose(db, registered, rationale):
    if not registered or registered != offer(db):
        raise ValueError("stale or unsupported environment proposal")
    identity = environment.propose(db,registered["current"],registered["proposed"],rationale)
    return dict(proposal=identity, requested_revision=registered["proposed"], status="pending")


def contract(revision, release, required=()):
    import re
    if not re.fullmatch("[0-9a-f]{40}",release) or revision!=accepted_arity.profiles()[1]:
        raise ValueError("unsupported release or revision")
    if set(required)-set(bootstrap.OPTIONAL):
        raise ValueError("unknown capability")
    def pin(path):
        return accepted_arity.product.sha((ROOT/path).read_bytes())
    return dict(version=1,scope="disposable synthetic arity checkout",backend="podman",
                revision=revision,release=release,probe=pin("tests/accepted-tip-podman.sh"),
                image_recipe=pin("runner/Containerfile.cli"),runtime_policy=pin("runner/preflight"),
                checkout=FIXTURE_BASE,checkout_policy=pin("runner/snapshot-handoff"),toolchain=accepted_arity.product.IMAGE,
                evaluator=accepted_arity.evaluator_pin(False),required=list(bootstrap.STAGES)+sorted(set(required)))


def preflight(db, spec):
    record=bootstrap.begin(db,spec)
    passed=[]
    try:
        proof=smoke(spec["revision"],spec["release"],passed)
    except (OSError,ValueError,subprocess.SubprocessError) as error:
        # Only expose a fixed classification; raw stderr and exception strings may contain paths.
        diagnostic=(getattr(error,"stderr",None) or "")[-4096:]
        if isinstance(diagnostic,bytes): diagnostic=diagnostic.decode(errors="replace")
        reason="namespace_denied" if ("bwrap" in diagnostic and
            any(term in diagnostic.lower() for term in ("operation not permitted","permission denied","no permissions"))) else None
        return bootstrap.finish(db,record,passed,reason)
    return bootstrap.finish(db,record,passed,proof=proof)


def smoke(revision, release, progress=None):
    import re
    if not re.fullmatch("[0-9a-f]{40}",release):
        raise ValueError("full reviewed release commit required")
    def git(*args):
        return subprocess.check_output(["git","-C",ROOT,*args],text=True).strip()
    if git("rev-parse","HEAD")!=release or git("status","--porcelain","--untracked-files=all"):
        raise ValueError("review requires a clean checkout of the exact release")
    nonce=secrets.token_hex(24)
    # Run exactly the reviewed fixture files from immutable Git objects in an isolated
    # temporary checkout. Ignore local Python/plugin overrides and user-provided receipts.
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["git","clone","--quiet","--no-local","--no-checkout","--",str(ROOT),tmp],check=True)
        subprocess.run(["git","-C",tmp,"checkout","--quiet","--detach",release],check=True)
        progress_file=Path(tmp)/".arc-bootstrap-progress"
        try:
            run = subprocess.run(["bash","tests/accepted-tip-podman.sh","serial"],cwd=tmp,
            env=dict(HOME=str(Path.home()),PATH="/usr/local/bin:/usr/bin:/bin",
                     XDG_RUNTIME_DIR=f"/run/user/{os.getuid()}",ARC_REVIEW_NONCE=nonce,
                     **({"ARC_BOOTSTRAP_PROGRESS":str(progress_file)} if progress is not None else {})),
            capture_output=True,text=True,timeout=600,check=True)
        finally:
            if progress is not None and progress_file.is_file():
                observed=progress_file.read_text().splitlines()
                if observed!=list(bootstrap.STAGES[:len(observed)]):
                    raise ValueError("unexpected bootstrap stage record")
                progress.extend(observed)
    proof=verify_smoke(run.stdout,revision,release,nonce)
    if progress is not None and (proof.get("base_commit")!=FIXTURE_BASE
            or not re.fullmatch("(?:sha256:)?[0-9a-f]{64}",proof.get("worker_image") or "")):
        raise ValueError("missing observed checkout or runtime identity")
    return proof


def verify_smoke(output, revision, release, nonce):
    import re
    matches=[json.loads(l[len("ARC_SMOKE "):]) for l in output.splitlines() if l.startswith("ARC_SMOKE ")]
    if len(matches)!=1 or matches[0].get("revision")!=revision or matches[0].get("nonce")!=nonce:
        raise ValueError("missing or mismatched worker smoke")
    proof=matches[0]
    if (proof.get("locked_build") is not True or proof.get("executed_test")!="operator_probe::locked_binary_runs"
            or proof.get("rust_image")!=accepted_arity.product.IMAGE):
        raise ValueError("missing pinned offline build or named test evidence")
    for key in ("accepted_commit","evaluation"):
        if not re.fullmatch("[a-f0-9]{"+("40" if key=="accepted_commit" else "64")+"}",proof.get(key,"")):
            raise ValueError("incomplete independent worker evidence")
    return dict(release=release,**proof)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base",type=Path)
    parser.add_argument("directory",type=Path)
    parser.add_argument("action",choices=("list","preflight","approve","reject"))
    parser.add_argument("--proposal")
    parser.add_argument("--reason")
    parser.add_argument("--release")
    parser.add_argument("--require",action="append",choices=bootstrap.OPTIONAL,default=[])
    args=parser.parse_args()
    with closing(connect(args.base,args.directory)) as db:
        if args.action=="list":
            rows=db.execute("SELECT id,prior,proposed,rationale,coalesce(verdict,'pending') FROM environment_proposals LEFT JOIN environment_decisions ON proposal=id")
            print(json.dumps([dict(zip(("id","prior","proposed","rationale","status"),r),bootstrap=bootstrap.latest(db,r[2])) for r in rows]))
            return
        if args.action!="preflight" and (not args.reason or not 1<=len(args.reason.strip())<=1024):
            raise ValueError("bounded operator reason required")
        row=db.execute("SELECT prior,proposed FROM environment_proposals WHERE id=?",(args.proposal,)).fetchone()
        if not row or db.execute("SELECT 1 FROM environment_decisions WHERE proposal=?",(args.proposal,)).fetchone():
            raise ValueError("unknown or already decided proposal")
        prior,revision=row
        if args.action=="reject":
            environment.decide(db,args.proposal,"rejected",environment.digest(args.reason),args.reason,{})
            return
        if row!=accepted_arity.profiles() or active(db)!=prior or not args.release:
            raise ValueError("stale or unsupported profile transition")
        previous=bootstrap.latest(db,revision)
        required=set(args.require)
        if previous:
            required.update(set(previous["contract"]["required"]) & set(bootstrap.OPTIONAL))
        spec=contract(revision,args.release,required)
        if args.action=="preflight":
            result=preflight(db,spec)
            print(json.dumps(result))
            return
        if previous is None:
            previous=preflight(db,spec)
        if previous["contract"]!=spec or previous["state"]!="verified":
            raise ValueError("incomplete bootstrap; inspect proposal evidence before approval")
        proof=previous["proof"]
        evidence=environment.digest(proof)
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS environment_smokes (digest TEXT PRIMARY KEY, proof TEXT NOT NULL)")
            db.execute("INSERT INTO environment_smokes VALUES(?,?)",(evidence,json.dumps(proof,sort_keys=True)))
        environment.decide(db,args.proposal,"approved",evidence,args.reason,{revision:evidence})
        print(json.dumps(dict(active=revision, evidence=evidence)))

if __name__=="__main__":
    main()
