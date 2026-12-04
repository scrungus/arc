"""Controller-only receipts for disposable environment reviews; no executable manifest fields."""
import json
import sqlite3

from .worker_environment import digest

STAGES = ("image_setup", "worker_start", "scoped_edit", "bad_build_repair",
          "artifact_roundtrip", "independent_good_bad_grade", "locked_build_test")
OPTIONAL = ("project_instructions", "private_input", "live_provider", "gpu")
HINTS = {
    "image_setup": "Check the registered image and offline build inputs.",
    "worker_start": "Check the runtime, scratch mounts and process launch policy.",
    "scoped_edit": "Verify the actual editing tool can write its registered path.",
    "bad_build_repair": "Verify a broken edit produces a compiler diagnostic before repair.",
    "artifact_roundtrip": "Verify the submitted tree digest survives collection.",
    "independent_good_bad_grade": "Run the pinned grader on the control and repaired tree.",
    "locked_build_test": "Run a locked offline build and the named test.",
    "image_unavailable": "Verify the approved local digest and image acquisition route.",
    "instructions_namespace_denied": "Review the supported method for reading the pinned project instructions under this sandbox.",
    "edit_namespace_denied": "Verify the registered editor works in this sandbox with a real scoped change.",
    "namespace_denied": "Review a supported sandbox/profile revision with the provisioner.",
    "unverified": "Register a dedicated probe and obtain any required operator permission."
}

def stderr_category(stderr):
    # Disclose only literals from this table. A tool error can block a probe but never pass one.
    tail=(stderr or "")[-4096:]
    if isinstance(tail,bytes):
        tail=tail.decode(errors="replace")
    tail=tail.lower()
    if "bwrap" in tail and any(term in tail for term in ("operation not permitted","permission denied","no permissions")):
        if "agents.md" in tail: return "instructions_namespace_denied"
        if "apply_patch" in tail: return "edit_namespace_denied"
        return "namespace_denied"
    if any(term in tail for term in ("image not known","manifest unknown","imagepullbackoff")):
        return "image_unavailable"
    return None


def table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS environment_bootstrap
        (attempt TEXT PRIMARY KEY, revision TEXT NOT NULL, record TEXT NOT NULL)""")

def latest(db, revision):
    table(db)
    row = db.execute("SELECT record FROM environment_bootstrap WHERE revision=? ORDER BY rowid DESC LIMIT 1",
                     (revision,)).fetchone()
    return json.loads(row[0]) if row else None

def attempt_id(contract):
    return digest({k:v for k,v in contract.items() if k!="required"})

def begin(db, contract):
    key = attempt_id(contract)
    record = dict(contract=contract, attempt=key, state="running", passed=[], untested=list(OPTIONAL))
    with db:
        table(db)
        try:
            db.execute("INSERT INTO environment_bootstrap VALUES(?,?,?)",
                       (key, contract["revision"], json.dumps(record)))
        except sqlite3.IntegrityError:
            raise ValueError("bootstrap already attempted; change a reviewed pin before retry") from None
    return record

def finish(db, record, passed, reason=None, proof=None):
    if list(STAGES[:len(passed)]) != passed:
        raise ValueError("non-sequential bootstrap observations")
    missing = [stage for stage in record["contract"]["required"] if stage not in passed]
    stage = next(iter(missing), None)
    ready = not missing and proof is not None and reason is None
    code = reason or (stage if stage in STAGES else "unverified")
    updated = dict(record, passed=passed, state="verified" if ready else "blocked",
                   first_missing=stage, reason=None if ready else code,
                   hint=None if ready else HINTS.get(code,HINTS["unverified"]), proof=proof,
                   retry=("not_needed" if ready else "verify_image_availability_before_new_attempt"
                          if code=="image_unavailable" else "change_reviewed_contract_or_supply_missing_probe"))
    with db:
        changed=db.execute("UPDATE environment_bootstrap SET record=? WHERE attempt=? AND record=?",
                           (json.dumps(updated),record["attempt"],json.dumps(record))).rowcount
        if changed!=1: raise ValueError("obsolete bootstrap attempt")
    return updated
