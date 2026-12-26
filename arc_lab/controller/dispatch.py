"""Drive one durable workspace transition per tick. Never replay a Job POST."""

import json
import time
import uuid

from .storage import approval_digest
from . import handoff, mounted
from . import workspace as ws
from .live_jobs import template


def job_limits(spec):
    limits = spec["live"].get("resources")
    if limits and "check" in spec.get("measurement", {}):
        # Portable diagnostics never allocate a GPU or bypass the CPU limits.
        return dict(limits, gpu_count=0, vram_mib=0, priority="normal")
    return limits


def reserve(db, work, request, image):
    spec = work["spec"]
    snap = spec["snapshot"]
    role = request["role"]
    op = str(work["operation"])
    parent = None
    attachments = {}
    if "promotion" in spec:
        ws.require(role == "grade")
        parent = spec["promotion"]["parent"]
    elif role != "mastermind":
        previous = (
            "mastermind" if role == "worker" or "nomination" in spec else "worker"
        )
        origin = spec.get("planner", op) if role == "worker" else op
        row, _, _, result = handoff.recover(db, origin, previous, archive=origin != op)
        ws.require(
            row["state"] == "collected"
            or (origin != op and row["state"] in ("cleaning", "removed"))
        )
        parent = str(row["attempt"])
        if role == "worker":
            attachments = mounted.decode_artifacts(json.loads(result))
    identity = dict(
        operation=op,
        role=role,
        campaign=work["campaign"],
        parent=parent,
        workspace=str(uuid.uuid4()),
        attempt=str(uuid.uuid4()),
        main=snap["main"],
        base=snap["base"],
        package=spec["live"]["package"],
        image=image,
        expires=int(time.time()) + spec["live"].get("workspace_seconds", 172800),
        limit=spec["live"].get("workspace_bytes", mounted.MAX_INPUT),
    )
    part = request.get("seed_batch", {}).get("part", request.get("grade_retry", 0)) if role == "grade" else 0
    if role != "grade":
        from .mcp import api, artifacts

        if role == "worker":
            ids = spec["plan"]["metadata"].get("artifact_ids", [])
            artifacts.attach(db, work["campaign"], ids, attachments)
        api.configure(request)
        if db.execute(
            """SELECT 1 FROM arc_campaign c WHERE c.name=%s AND
            (external_hosts <> '[]' OR EXISTS(SELECT 1 FROM arc_secret_grant WHERE campaign=c.name))""",
            (work["campaign"],),
        ).fetchone():
            request["mcp"]["environment"] = True
        from .mcp import registry

        request["mcp"]["profile"] = registry.profile(role, spec)
    key = handoff.allocate(db, identity, mounted.pack(request, attachments), part=part)
    if role != "grade":
        api.issue(db, identity, request)
    return dict(
        workspace=identity["workspace"],
        manifest=key,
        resources=job_limits(spec),
    )


def restore(db, op, role, body, uid):
    """Recover the exact packet approved by the previous release, never a fresh prompt."""
    key = body["metadata"]["annotations"]["arc.io/spec"]
    recovered = handoff.recover(db, op, role, archive=True, key=key)
    ws.require(recovered is not None)
    row, raw, files, _ = recovered
    ws.require(key == row["manifest"] and (not uid or uid == str(row["job_uid"])))
    request = mounted.unpack(files)
    ws.require(request["operation"] == str(op) and request["role"] == role)
    return request, recovered


def verify_grant(leader, op, workspace):
    """Recheck access outside the transaction before authorising a new Job."""
    db = leader.db
    target = db.execute(
        """SELECT c.name,c.repository,c.github_project FROM arc_work w
           JOIN arc_campaign c ON c.name=w.campaign
           WHERE w.operation=%s AND w.spec ? 'intent_epoch' AND c.desired='running'
           AND NOT EXISTS (SELECT FROM arc_workspace_event
                           WHERE workspace=%s AND state='dispatching')""",
        (op, workspace),
    ).fetchone()
    if target:
        with leader.backend.live.repository(
            target["name"], target["repository"], *([target["github_project"]] if target["github_project"] else [])
        ) as repo:
            repo.heads()
    return target


def poll(leader, runtime, request, body, resources=None, *, recovered=None, observe_only=False):
    db = leader.db
    op, role = request["operation"], request["role"]
    row, raw, files, result = recovered or handoff.recover(
        db, op, role, key=body["metadata"]["annotations"]["arc.io/spec"]
    )
    key = row["manifest"]
    collected = row["state"] == "collected"
    # Expiry blocks all new use. Already verified results still need settlement.
    meta = ws.open_manifest(raw, key, at=0 if collected else None)
    ws.require(mounted.unpack(files) == request)
    ws.require(body["metadata"]["annotations"]["arc.io/spec"] == key)
    if collected:
        record = mounted.check_result(
            request,
            key,
            dict(binding=key, result=row["result"], size=len(result)),
            result,
        )
        record.pop("attachments", None)
        return "completed", str(row["job_uid"]), record
    ws.require(body == template(meta["image"], request, dict(row, resources=resources)))
    io = runtime.workspace

    def move(state, claims, job=None, output=None):
        with db.transaction():
            leader.fence()
            handoff.advance(db, op, role, key, state, *claims, job, output)

    if observe_only and row["state"] not in ("sealed","consuming"):
        return
    if row["state"] == "allocated":
        move("preparing", io.claims(row, create=True))
        return
    claims = io.claims(row, create=False)
    ws.require(claims == (str(row["claim_uid"]), str(row["output_uid"])))
    if row["state"] == "preparing":
        if io.prepare(row, raw, files):
            move("sealed", claims)
        return
    uid = str(row["job_uid"]) if row["job_uid"] else None
    if row["state"] == "sealed":
        grant = None if observe_only else verify_grant(leader, op, row["workspace"])
        with db.transaction():
            leader.fence()
            from .storage import lock_owner
            lock_owner(db, op)
            owner = db.execute(
                """SELECT c.*,w.spec,w.cancel_reason FROM arc_work w JOIN arc_campaign c
                             ON w.campaign=c.name WHERE w.operation=%s FOR UPDATE""",
                (op,),
            ).fetchone()
            intent = db.execute(
                """SELECT 1 FROM arc_workspace_event
                                 WHERE workspace=%s AND state='dispatching'""",
                (row["workspace"],),
            ).fetchone()
            if not intent:
                if observe_only or owner["cancel_reason"]:
                    return
                if "intent_epoch" in owner["spec"] and owner["desired"]!="running":
                    # Pause won the race with preparation. The next pass drains it.
                    return
                if "promotion" in owner["spec"]:
                    from .qualification import eligible

                    ws.require(role == "grade" and eligible(owner, owner["spec"]))
                else:
                    ws.require(owner["desired"] == "running")
                    if "intent_epoch" in owner["spec"]:
                        from . import live
                        from .storage import digest, encode

                        spec = owner["spec"]
                        ws.require(
                            grant and all(owner[k] == v for k, v in grant.items())
                            and owner["run_intent"] == "running"
                            and owner["intent_epoch"] == spec["intent_epoch"]
                            and owner["approved"] == spec["revision"]
                            and owner["approval_binding"] == approval_digest(live.policy(owner))
                            and not owner["blockers"]
                            and owner["unknowns"] == owner["waived_unknowns"]
                        )
                    if role != "grade":
                        from . import incidents, live, scheduling

                        stale = False
                        spec = owner["spec"]
                        if (
                            role == "worker"
                            and spec.get("planner")
                            and spec.get("plan")
                        ):
                            from . import agenda

                            origin = scheduling.parent(db, owner, spec["plan"]["id"])
                            stale = (
                                not origin
                                or str(origin["operation"]) != spec["planner"]
                                or not agenda.current(db, owner["name"], spec)
                            )
                        if stale or not scheduling.refit(db, owner, op):
                            work = dict(operation=op, campaign=owner["name"], spec=owner["spec"])
                            ws.require(incidents.cancel_unsubmitted(db, work, role, withdraw=True))
                            live.defer_unissued(db, work, owner)
                            return
                    from .evolution import current

                    ws.require(current(owner, owner["spec"]))
                handoff.record(db, row["workspace"], "dispatching")
        if not intent:
            uid = runtime.dispatch(body)
    else:
        ws.require(row["state"] == "consuming")
    state, observed, header = runtime.observe(body, uid)
    if body["metadata"].get("namespace") == "gpu-batch" and runtime.observation:
        phase, reason = runtime.observation
        with db.transaction():
            leader.fence()
            db.execute(
                """INSERT INTO arc_gpu_event(operation,phase,job_uid,reason,part)
                        VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                (op, phase, observed or uid, reason, row["part"]),
            )
    if state == "unknown" or not observed or uid and uid != observed:
        return "unknown", uid, None
    if row["state"] == "sealed":
        move("consuming", claims, observed)
    if state == "submitted" or (role == "grade" and state == "grade_failed"):
        return state, observed, None
    ws.require(state == "completed" and header is not None)
    output = io.collect(row)
    if output is None:
        return
    record = mounted.check_result(request, key, header, output)
    move("collected", claims, observed, output)
    io.acknowledge(row)
    record.pop("attachments", None)
    return state, observed, record
