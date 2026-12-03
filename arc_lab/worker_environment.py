"""Controller-owned environment proposals. Revision references are inert SHA-256 IDs."""
import hashlib
import json
import re


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def pinned(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("immutable digest required")
    return value


def initialize(db, initial):
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS worker_environment (singleton INTEGER PRIMARY KEY CHECK(singleton=1), origin TEXT NOT NULL, active TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS environment_proposals (id TEXT PRIMARY KEY, prior TEXT NOT NULL, proposed TEXT NOT NULL, rationale TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS environment_decisions (proposal TEXT PRIMARY KEY, verdict TEXT NOT NULL, evidence TEXT NOT NULL, reason TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS job_environments (job TEXT PRIMARY KEY, revision TEXT NOT NULL)")
        db.execute("INSERT OR IGNORE INTO worker_environment VALUES(1,?,?)", (pinned(initial), initial))
        if db.execute("SELECT origin FROM worker_environment").fetchone()[0] != initial:
            raise ValueError("environment origin mismatch")


def propose(db, prior, proposed, rationale):
    if not isinstance(rationale,str) or not 1 <= len(rationale.strip()) <= 1024 or prior == proposed:
        raise ValueError("distinct revision and bounded rationale required")
    terms = (pinned(prior), pinned(proposed), rationale.strip())
    identity = digest(terms)
    with db:
        db.execute("INSERT OR IGNORE INTO environment_proposals VALUES(?,?,?,?)", (identity,*terms))
    return identity


def decide(db, proposal, verdict, evidence, reason, verified_revisions):
    """Trusted operator entry. verified_revisions comes from independent local validation."""
    if verdict not in ("approved","rejected") or not isinstance(reason,str) or not 1 <= len(reason.strip()) <= 1024:
        raise ValueError("invalid decision")
    terms = (verdict,pinned(evidence),reason.strip())
    with db:
        db.execute("BEGIN IMMEDIATE")
        old = db.execute("SELECT verdict,evidence,reason FROM environment_decisions WHERE proposal=?", (proposal,)).fetchone()
        if old:
            if tuple(old) != terms:
                raise ValueError("decision already recorded")
            return
        row = db.execute("SELECT prior,proposed FROM environment_proposals WHERE id=?", (proposal,)).fetchone()
        if not row:
            raise ValueError("proposal missing")
        if verdict == "approved":
            if verified_revisions.get(row[1]) != evidence:
                raise ValueError("operator validation missing")
            if db.execute("UPDATE worker_environment SET active=? WHERE singleton=1 AND active=?", (row[1],row[0])).rowcount != 1:
                raise ValueError("proposal base is stale")
        db.execute("INSERT INTO environment_decisions VALUES(?,?,?,?)",(proposal,*terms))


def bind(db, job):
    with db:
        db.execute("INSERT OR IGNORE INTO job_environments SELECT ?,active FROM worker_environment WHERE singleton=1",(job,))
        return db.execute("SELECT revision FROM job_environments WHERE job=?", (job,)).fetchone()[0]
