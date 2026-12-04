"""Controller integration for the scoped Rust fixture only. No worker-facing import API."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from . import bootstrap
from .worker_environment import digest

PRODUCER = "6545f97aef682b14e20ff0239a01f1f4a4867f3c"
CAPABILITIES = (*bootstrap.STAGES[:5], "independent_exact_tree", "rustc_build_run")
UNPROVEN = ("representative_checkout_input","representative_patch_output","independent_good_bad_grade", "locked_build_test", *bootstrap.OPTIONAL)
FIXTURE_REV = "607bf742f4afcac3c157db0527980ec2595384cf"
PINS = "07345a9a4bb05a09d1241c693328adf600510b98a49a9dcb279ac314bf771654"
FINAL = "0fe8c3513afe50c6763707c873d47aef6fbc36ce556e44e78e84cb7bd55042d5"


def failure(reason, stderr=b""):
    """Inputs are controller observations, never a model verdict. Failure grants no credit."""
    if reason in ("ImagePullBackOff","ErrImagePull"):
        return {"stage":"image_setup","reason":"image_unavailable","retry":"after_verified_image_availability"}
    if reason == "independent fixed build did not complete":
        return {"stage":"independent_build","reason":"build_exit_unverified","retry":"reconcile_build_status"}
    if reason == "independent synthetic grade failed":
        return {"stage":"independent_exact_tree","reason":"candidate_mismatch","retry":"changed_candidate_or_policy"}
    code=bootstrap.stderr_category(stderr)
    if code in ("edit_namespace_denied","instructions_namespace_denied","namespace_denied"):
        return {"stage":"scoped_edit" if code=="edit_namespace_denied" else "worker_start",
                "reason":code,"retry":"changed_reviewed_policy"}
    return {"stage":"unknown","reason":"insufficient_verified_evidence","retry":"reconcile_existing_operation"}


def verify_producer(producer,scoped_job):
    # Fail before invoking the transport if the registered verifier or renderer changed.
    for module,expected in ((producer,"40f4c9c865d26bc5d110b4df7b079e545bbcda7247976c10f733005cf259fe2e"),(scoped_job,"136c97ef7049cfdf608637cdc20ef5e35b1978e43813ecb97db835b2b0b70e4b")):
        if hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()!=expected:
            raise ValueError("changed registered producer")


PINSET = "485a1f8ecaf690a20a2913e66554ea274019675126bbd353167269551032726e"
POLICY = "025b2d1652f39303cd74bac987cb2f7dca4ca73c5af0cc4a731403f14686ded4"


def registered_pins(scoped_job):
    template=scoped_job.job("00000000-0000-4000-8000-000000000001")
    if digest(template)!=POLICY:
        raise ValueError("changed scoped job policy")
    spec=template["spec"]["template"]["spec"]
    return dict(producer=PRODUCER,backend="k3s",fixture_revision=FIXTURE_REV,image_manifest=PINS,
                job_policy=POLICY,images={c["name"]:c["image"] for c in spec["initContainers"]+spec["containers"]})


def begin_attempt(db,operation,origin,pins):
    db.execute("""CREATE TABLE IF NOT EXISTS scoped_bootstrap_attempts
        (operation TEXT PRIMARY KEY, origin TEXT NOT NULL, pins TEXT NOT NULL, outcome TEXT)""")
    db.execute("INSERT INTO scoped_bootstrap_attempts VALUES(?,?,?,NULL)",
               (operation,origin,json.dumps(pins,sort_keys=True)))


def observe(db, *, operation, job_uid, required, producer, scoped_job, request, expected_pod_uid=None):
    """Trusted composition seam. Caller supplies registered modules and controller API transport.

    Always recollect from an already admitted Job. No caller-supplied report, file, passing
    flag or Pod UID. This records an observation; it neither submits work nor activates a profile.
    """
    origin="controller_api" if request is producer.kube.api else "simulated_api"
    if set(required)-set(CAPABILITIES+UNPROVEN):
        raise ValueError("unregistered scope")
    verify_producer(producer,scoped_job)
    registered_pins(scoped_job)
    with TemporaryDirectory() as tmp:
        try:
            path=producer.collect(operation,job_uid,Path(tmp),request=request,scoped=True)
        except ValueError as exc:
            result=dict(origin=origin,activation="blocked",passed=[],failure=failure(str(exc)))
            resource=Path(tmp)/"resources"/("checkout-"+operation+".json")
            if not resource.exists():
                return result
            row=json.loads(resource.read_bytes())
            if (row.get("operation")!=operation or row.get("job_uid")!=job_uid or
                    not expected_pod_uid or row.get("pod_uid")!=expected_pod_uid or row.get("container")!="worker"):
                if expected_pod_uid is not None: raise ValueError("unbound scoped resource receipt") from None
                return result
            # File exists only after the pinned collector checked template, ownership and Pod UID.
            # Only its validated diagnostic is retained, never raw supervisor output.
            diag=row.get("diagnostic")
            code=row.get("exit")
            if type(code) is int:
                result["failure"]["exit"]=code
            if diag and type(code) is int and code!=0:
                result["failure"]=dict(stage=diag["stage"],reason=diag["stderr"],exit=code,
                                       diagnostic=diag,retry="review_worker_preflight")
            result.update(job_uid=job_uid,pod_uid=expected_pod_uid)
            return result
        raw=path.read_bytes()
        proof=json.loads(raw)
    bound=proof["collector"]
    if (proof["operation"]!=operation or proof["job_uid"]!=job_uid or not proof["pod_uid"]
            or (expected_pod_uid is not None and proof["pod_uid"]!=expected_pod_uid)
            or bound["operation"]!=operation or bound["revision"]!=FIXTURE_REV or bound["environment"]!=PINS
            or proof["candidate_sha256"]!=FINAL):
        raise ValueError("unbound scoped collector receipt")
    pins=registered_pins(scoped_job)
    key=digest([origin,operation,job_uid])
    # The verifier compares the complete candidate to its registered FINAL bytes.
    artifact=dict(transport="collector_pod_log",direction="outbound",payload_type="fixed_synthetic_rust_file",
                  verified_payload_bytes=len(producer.FINAL.encode()),max_encoded_frame_bytes=48000)
    receipt=dict(artifact=artifact,origin=origin,operation=operation,job_uid=job_uid,pod_uid=proof["pod_uid"],
                 candidate=FINAL,collector_sha256=hashlib.sha256(raw).hexdigest(),pins=pins)
    # The collector also samples mutable metrics. Replay identity uses immutable terminal facts.
    identity=digest({k:v for k,v in receipt.items() if k!="collector_sha256"})
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS k3s_bootstrap_observations (id TEXT PRIMARY KEY, identity TEXT NOT NULL, receipt TEXT NOT NULL)")
        db.execute("INSERT OR IGNORE INTO k3s_bootstrap_observations VALUES(?,?,?)",(key,identity,json.dumps(receipt)))
        known,saved=db.execute("SELECT identity,receipt FROM k3s_bootstrap_observations WHERE id=?",(key,)).fetchone()
        if known!=identity: raise ValueError("conflicting observed terminal")
    return dict(receipt=json.loads(saved),passed=list(CAPABILITIES),untested=list(UNPROVEN),
                missing=sorted(set(required)-set(CAPABILITIES)),activation="operator_review_required" if
                origin=="controller_api" and not set(required)-set(CAPABILITIES) else "blocked")


def planner_evidence(db):
    """Most recent admitted controller attempt for the exact rendered template (including failures)."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='scoped_bootstrap_attempts'").fetchone():
        return None
    rows=db.execute("""SELECT operation,pins,outcome FROM scoped_bootstrap_attempts
        WHERE origin='controller_api' ORDER BY rowid DESC""")
    row=next((row for row in rows if digest(json.loads(row[1]))==PINSET),None)
    if not row: return None
    operation,pins,outcome=row
    packet=dict(operation=operation,backend="k3s",scope="fixed synthetic Rust fixture",
                pins=json.loads(pins),passed=[],untested=list(CAPABILITIES+UNPROVEN))
    if not outcome: return dict(packet,state="unreconciled")
    result=json.loads(outcome)
    if "receipt" not in result:
        return dict(packet,state="blocked",failure=result["failure"],
                    **{k:result[k] for k in ("job_uid","pod_uid") if k in result})
    receipt=result["receipt"]
    if receipt["origin"]!="controller_api" or receipt["operation"]!=operation or receipt["pins"]!=packet["pins"]:
        raise ValueError("unbound planner evidence")
    return dict(packet,state="observed",evidence_sha256=receipt["collector_sha256"],
                artifact=receipt["artifact"],passed=list(CAPABILITIES),untested=list(UNPROVEN))
