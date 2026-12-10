"""Bounded catalog scheduler. Call only while holding the commission's two flock locks."""

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import closing
import json
import sqlite3
import time
from uuid import uuid4

from arc_lab import limit_policy, token_usage
from arc_lab.bounded_loop import digest, encode
from . import task_catalog


def policy(path, pin, catalog):
    data = path.read_bytes()
    if len(data) > 8192 or digest(data) != pin:
        raise ValueError("async policy digest mismatch")
    cfg = json.loads(data)
    bounds = dict(
        version=(1, 1),
        workers=(1, 2),
        planner_calls=(1, 8),
        mastermind_exposure=(1, 1000000),
        worker_exposure=(1, 1000000),
    )
    if not isinstance(cfg, dict) or set(cfg) - {"role_limits", "job_limits", "login_profile"} != set(
        bounds
    ) | {"dependencies"}:
        raise ValueError("invalid async policy")
    cfg.setdefault("login_profile", "shared")
    if cfg["login_profile"] not in ("shared", "exclusive"):
        raise ValueError("invalid async login profile mode")
    for name, (low, high) in bounds.items():
        if type(cfg[name]) != int or not low <= cfg[name] <= high:
            raise ValueError("invalid " + name)
    deps = cfg["dependencies"]
    if not isinstance(deps, dict) or set(deps) != set(catalog):
        raise ValueError("declare dependencies for every catalog task")
    for option, keys in (
        ("role_limits", {"worker", "mastermind"}),
        ("job_limits", set(catalog)),
    ):
        limits = cfg.get(option, {})
        if (
            not isinstance(limits, dict)
            or not set(limits) <= keys
            or any(type(v) != int or not 0 <= v < 2**63 for v in limits.values())
        ):
            raise ValueError("invalid " + option)
    ready = set()
    for name, parents in deps.items():
        if not isinstance(parents, list) or not all(
            isinstance(p, str) and p in catalog for p in parents
        ):
            raise ValueError("unknown dependency")
    for _ in deps:
        ready.update(k for k, v in deps.items() if set(v) <= ready)
    if ready != set(deps):
        raise ValueError("cyclic dependency")
    return cfg


def initialize(db):
    token_usage.initialize(db)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS campaign_role_limits(role TEXT PRIMARY KEY,token_limit INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS async_runs(run TEXT PRIMARY KEY, contract TEXT NOT NULL, result TEXT);
    CREATE TABLE IF NOT EXISTS async_events(seq INTEGER PRIMARY KEY, job TEXT UNIQUE NOT NULL,
      state TEXT NOT NULL, detail TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS async_deadlines(run TEXT PRIMARY KEY, deadline INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS async_profile_slots(id TEXT PRIMARY KEY,slot TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS async_receipts(id TEXT PRIMARY KEY, receipt TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS async_ops(
      id TEXT PRIMARY KEY, run TEXT NOT NULL, name TEXT NOT NULL, role TEXT NOT NULL,
      phase TEXT NOT NULL, exposure INTEGER NOT NULL, packet TEXT NOT NULL, result TEXT,
      UNIQUE(run,name));
    CREATE TABLE IF NOT EXISTS codex_roles(operation TEXT PRIMARY KEY REFERENCES codex_attempts(operation),
      role TEXT NOT NULL, requested_model TEXT, requested_effort TEXT);
    """)


def reserve(
    db,
    run,
    name,
    role,
    exposure,
    cap,
    packet,
    slots,
    *,
    headroom=0,
    job_limit=None,
    login_profile="shared",
    launch_check=None,
):
    """The caller's writer lock excludes legacy dispatch; SQLite serializes receipt updates."""
    if login_profile not in ("shared", "exclusive"):
        raise ValueError("invalid async login profile mode")
    op = str(uuid4())
    if launch_check:
        launch_check(db, op, role["role"])
    with db:
        db.execute("BEGIN IMMEDIATE")
        usage = token_usage.summary(db)
        active, held = db.execute(
            """SELECT count(*),coalesce(sum(exposure),0) FROM async_ops
          JOIN codex_attempts ON operation=id WHERE run=? AND phase='invoking' AND input_total IS NULL""",
            (run,),
        ).fetchone()
        if (
            token_usage.receipt_waiver.blocks(usage) != active
            or db.execute(
                "SELECT 1 FROM async_ops WHERE phase='unknown' LIMIT 1"
            ).fetchone()
        ):
            raise RuntimeError("unresolved Codex usage or outcome")
        if limit_policy.mode(db) == "soft" and limit_policy.active(db):
            raise RuntimeError("unfinished serial task")
        if job_limit is not None and exposure > job_limit:
            return None
        remaining = token_usage.role_remaining(db, role["role"])
        held_role = db.execute(
            """SELECT coalesce(sum(exposure),0) FROM async_ops JOIN codex_attempts
              ON operation=id WHERE run=? AND role=? AND phase='invoking' AND input_total IS NULL""",
            (run, role["role"]),
        ).fetchone()[0]
        if remaining is not None and held_role + exposure > remaining:
            return None
        if usage["known_tokens"] + held + exposure + headroom > min(cap,usage.get("measured_admission_ceiling",cap)):
            return None
        if (
            role["role"] == "worker"
            and db.execute(
                """SELECT count(*) FROM async_ops WHERE run=?
                AND role='worker' AND phase IN ('invoking','answered','evaluating')""",
                (run,),
            ).fetchone()[0]
            >= slots
        ):
            return None
        slot = "shared"
        if login_profile == "exclusive":
            pool = (["mastermind"] if role["role"] == "mastermind"
                    else [f"worker-{n + 1}" for n in range(slots)])
            used = {r[0] for r in db.execute(
                "SELECT slot FROM async_profile_slots JOIN async_ops USING(id) WHERE phase='invoking'")}
            slot = next((s for s in pool if s not in used), None)
            if slot is None:
                return None
        db.execute("INSERT INTO async_profile_slots VALUES(?,?)", (op, slot))
        db.execute(
            "INSERT INTO async_ops VALUES(?,?,?,?,?,?,?,NULL)",
            (op, run, name, role["role"], "invoking", exposure, json.dumps(packet)),
        )
        db.execute(
            "INSERT INTO codex_attempts(operation,baseline_input,baseline_output) VALUES(?,0,0)",
            (op,),
        )
        db.execute(
            "INSERT INTO codex_roles VALUES(?,?,?,?)",
            (op, role["role"], role["requested_model"], role["requested_effort"]),
        )
    return op


def perform(path, op, packet, role, invoke, seeds=None):
    with closing(sqlite3.connect(path)) as db:

        def charge(receipt):
            return token_usage.observe(
                db, op, receipt.get("thread"), receipt.get("usage")
            )

        from arc_lab import launcher

        charge.operation_id = op
        charge.profile_slot = db.execute(
            "SELECT slot FROM async_profile_slots WHERE id=?", (op,)).fetchone()[0]
        charge.launch_phase = lambda name, code: launcher.phase(db, op, name, code)
        from arc_lab import worker_result
        if role["role"] == "worker":
            worker_result.start(db, op)
            charge.launch_phase.archive = lambda data: worker_result.capture(db, op, data)
        if seeds:
            charge.launch_phase.tree_seed, charge.launch_phase.vendor_seed = seeds
            charge.launch_phase.cargo_feedback = "worker_check" in packet
        try:
            answer, receipt = invoke(packet, charge, role)
            if not charge(receipt):
                raise ValueError("unknown receipt")
            if len(encode(answer)) > (65536 if seeds else 16384):
                raise ValueError("oversized response")
            if role["role"] == "mastermind":
                worker_result.acknowledge(db, op, receipt)
            value = dict(answer=answer, receipt=receipt)
            phase = "answered"
            if role["role"] == "worker" and worker_result.reason(answer) is not None:
                phase = "declined"
                value = dict(archive_ref=op,
                             output_sha=receipt["output_sha"])
        except Exception as exc:
            if role["role"] == "mastermind":
                worker_result.release_before_exec(db, op)
            known = db.execute(
                "SELECT input_total FROM codex_attempts WHERE operation=?", (op,)
            ).fetchone()[0]
            phase = "unknown" if known is None else "failed"
            value = dict(reason=type(exc).__name__)
        with db:
            if role["role"] == "worker" and phase != "answered":
                db.execute(
                    "INSERT INTO async_events(job,state,detail) VALUES(?,?,?)",
                    (op, phase, json.dumps(dict(value, archive_ref=op))),
                )
            if phase == "declined":
                db.execute("UPDATE worker_archives SET result_reason=? WHERE operation=?", (answer["reason"], op))
            if phase in ("answered", "declined"):
                db.execute(
                    "INSERT INTO async_receipts VALUES(?,?)", (op, json.dumps(receipt))
                )
            db.execute(
                "UPDATE async_ops SET phase=?, result=? WHERE id=?",
                (phase, json.dumps(value), op),
            )


def grade(path, op, state, spec, answer, progression=None):
    with closing(sqlite3.connect(path)) as db:
        try:
            work = state / op
            work.mkdir(mode=0o700)
            if progression:
                packet=json.loads(db.execute("SELECT packet FROM async_ops WHERE id=?",(op,)).fetchone()[0])
                artifact=progression.grade(spec["id"],packet,answer)
                phase=artifact["progression"]
                if phase=="accepted":
                    phase="passed"
                result=dict(artifact, journal_job=packet["decision_id"])
            else:
                artifact = task_catalog.evaluate(answer, work, spec)
                phase = "passed" if artifact["verdict"] == "passed" else "failed"
                result = {
                    k: artifact[k]
                    for k in (
                        "verdict",
                        "patch_sha256",
                        "evaluator_sha256",
                        "revision",
                        "cases",
                    )
                }
        except Exception as exc:
            phase, result = "failed", dict(reason=type(exc).__name__)
        result["archive_ref"] = op
        result["task_sha256"] = digest(encode(spec))
        result["evaluator"] = spec.get("evaluator")
        with db:
            db.execute(
                "UPDATE async_ops SET phase=?,result=? WHERE id=?",
                (phase, json.dumps(result), op),
            )
            db.execute(
                "INSERT INTO async_events(job,state,detail) VALUES(?,?,?)",
                (op, phase, json.dumps(result)),
            )


def compact_offer(db, run_id, commission, offer, turn, recall):
    """Build one fresh wire packet from durable earlier admitted offers."""
    from .handoff import bounded, compact

    previous = db.execute(
        "SELECT packet FROM async_ops WHERE run=? AND role='mastermind' ORDER BY rowid DESC LIMIT 1",
        (run_id,),
    ).fetchone()
    seen = (
        {e["event_id"] for e in json.loads(previous[0])["events"]}
        if previous
        else set()
    )
    fresh = [e for e in offer["events"] if e["event_id"] not in seen]
    scoped = dict(commission)
    policy_pin = scoped.pop("async_policy_sha256")
    # A verified backend snapshot predates this tranche; index it as history.
    snapshot = scoped.pop("verified_backend_observation", None)
    if snapshot is not None:
        record = dict(
            choice="backend_observation",
            evidence_sha256=digest(encode(snapshot)),
            summary=snapshot,
        )
        scoped["research_context"] = [
            *scoped.get("research_context", []),
            {"results": [record]},
        ]
    packet = compact(
        dict(
            commission=scoped,
            available=offer["available"],
            instructions=offer["instructions"],
            turn=turn,
        ),
        recall,
    )
    packet["history"] = {
        pin: entry if pin in recall or isinstance(entry, str) else entry[0]
        for pin, entry in packet["history"].items()
    }
    packet["instructions"] = offer["instructions"]
    packet["async_policy_sha256"] = policy_pin
    packet["jobs"] = offer["jobs"]
    packet["events"] = fresh
    if "conflicts" in offer:
        packet["conflicts"] = offer["conflicts"]
    return bounded(packet)


def run(
    db,
    path,
    state,
    commission,
    catalog,
    cfg,
    roles,
    cap,
    invoke,
    compact_recall=None,
    launch_check=None,
    progression=None,
):
    initialize(db)
    run_id = str(state.resolve())
    contract = digest(
        encode(
            [commission, catalog, cfg, roles, cap]
            + ([] if compact_recall is None else [compact_recall])
        )
    )
    with db:
        if db.execute(
            "SELECT 1 FROM async_runs WHERE run!=? AND result IS NULL", (run_id,)
        ).fetchone():
            raise RuntimeError("unfinished asynchronous tranche")
        prior = db.execute(
            "SELECT contract,result FROM async_runs WHERE run=?", (run_id,)
        ).fetchone()
        if prior and prior[0] != contract:
            raise ValueError("async contract changed")
        if prior and prior[1]:
            return checkpoint(db, state, commission, json.loads(prior[1]))
        if not prior and (
            token_usage.receipt_waiver.blocks(token_usage.summary(db))
            or db.execute(
                "SELECT 1 FROM async_ops WHERE phase='unknown' LIMIT 1"
            ).fetchone()
            or (limit_policy.mode(db) == "soft" and limit_policy.active(db))
        ):
            raise RuntimeError("campaign has unresolved prior work")
        if not prior and (state / "loop.db").exists():
            raise ValueError("state directory already used")
        for role, limit in cfg.get("role_limits", {}).items():
            db.execute(
                "INSERT OR IGNORE INTO campaign_role_limits VALUES(?,?)", (role, limit)
            )
            if db.execute(
                "SELECT token_limit FROM campaign_role_limits WHERE role=?", (role,)
            ).fetchone() != (limit,):
                raise ValueError("saved role allowance differs")
            token_usage.role_remaining(db, role)
        db.execute(
            "INSERT OR IGNORE INTO async_runs VALUES(?,?,NULL)", (run_id, contract)
        )
        db.execute(
            "INSERT OR IGNORE INTO async_deadlines VALUES(?,?)",
            (run_id, int(time.time()) + 1200),
        )
        (deadline,) = db.execute(
            "SELECT deadline FROM async_deadlines WHERE run=?", (run_id,)
        ).fetchone()
        # No provider call is repeated after loss of the owning controller.
        db.execute(
            """UPDATE async_ops SET phase='unknown' WHERE run=? AND phase IN ('invoking','evaluating')""",
            (run_id,),
        )
    pending = {}
    stop = None
    with ThreadPoolExecutor(max_workers=cfg["workers"]) as pool:
        while True:
            for future in list(pending):
                if future.done():
                    future.result()
                    del pending[future]
            rows = db.execute(
                "SELECT id,name,role,phase,result FROM async_ops WHERE run=? ORDER BY rowid",
                (run_id,),
            ).fetchall()
            workers = {
                name: (op, phase)
                for op, name, role, phase, _ in rows
                if role == "worker"
            }
            planners = [r for r in rows if r[2] == "mastermind"]
            if time.time() >= deadline:
                stop = "admission deadline reached"
            if any(r[3] == "unknown" for r in rows):
                stop = "unresolved outcome"
            events = [
                dict(
                    event_id=seq,
                    job_id=op,
                    task=name,
                    state=phase,
                    **json.loads(detail),
                )
                for seq, op, name, phase, detail in db.execute(
                    """SELECT seq,job,name,e.state,detail
                          FROM async_events e JOIN async_ops ON job=id WHERE run=? ORDER BY seq""",
                    (run_id,),
                )
            ]
            for op, name, role, phase, value in rows:
                if role == "worker" and phase == "answered":
                    with db:
                        db.execute(
                            "UPDATE async_ops SET phase='evaluating' WHERE id=?", (op,)
                        )
                    pending[
                        pool.submit(
                            grade,
                            path,
                            op,
                            state,
                            catalog[name],
                            json.loads(value)["answer"],
                            *([progression] if progression else []),
                        )
                    ] = op
            conflicts = progression.conflicts() if progression else []
            available = [
                k
                for k, parents in cfg["dependencies"].items()
                if (not progression or k != "resolve-arity" or len(conflicts)==1)
                and k not in workers
                and cfg.get("job_limits", {}).get(k, cfg["worker_exposure"])
                >= cfg["worker_exposure"]
                and all(workers.get(p, (None, None))[1] == "passed" for p in parents)
            ]
            worker_remaining = token_usage.role_remaining(db, "worker")
            if worker_remaining is not None:
                worker_held = db.execute(
                    """SELECT coalesce(sum(exposure),0) FROM async_ops JOIN codex_attempts
                    ON operation=id WHERE run=? AND role='worker' AND input_total IS NULL AND phase='invoking'""",
                    (run_id,),
                ).fetchone()[0]
                if worker_remaining - worker_held < cfg["worker_exposure"]:
                    available = []
            active = any(
                p in ("invoking", "answered", "evaluating") for _, p in workers.values()
            )
            slots = cfg["workers"] - sum(
                p in ("invoking", "answered", "evaluating") for _, p in workers.values()
            )
            if planners and planners[-1][3] == "answered":
                op, _, _, _, value = planners[-1]
                proposal = json.loads(value)["answer"]
                offer = json.loads(
                    db.execute(
                        "SELECT packet FROM async_ops WHERE id=?", (op,)
                    ).fetchone()[0]
                )["available"]
                # An already-created job also proves consumption if the controller died after reserve.
                choice = proposal.get("choice") if isinstance(proposal, dict) else None
                if (
                    not isinstance(choice, str)
                    or set(proposal) != {"choice", "prediction"}
                    or not isinstance(proposal["prediction"], str)
                    or len(proposal["prediction"]) > 1024
                ):
                    stop = "invalid planner decision"
                elif choice == "wait":
                    if not any(
                        j["state"] in ("invoking", "answered", "evaluating")
                        for j in json.loads(
                            db.execute(
                                "SELECT packet FROM async_ops WHERE id=?", (op,)
                            ).fetchone()[0]
                        )["jobs"].values()
                    ):
                        stop = "invalid planner wait"
                elif choice == "stop":
                    stop = "planner stopped"
                elif (
                    choice in workers
                    and json.loads(
                        db.execute(
                            "SELECT packet FROM async_ops WHERE id=?",
                            (workers[choice][0],),
                        ).fetchone()[0]
                    ).get("decision_id")
                    == op
                ):
                    pass
                elif choice not in offer or choice not in available or not slots:
                    stop = "invalid planner selection"
                elif not stop:
                    if choice=="resolve-arity" and progression:
                        selected_offer=json.loads(db.execute("SELECT packet FROM async_ops WHERE id=?",(op,)).fetchone()[0])
                        if selected_offer.get("conflicts") != conflicts:
                            raise ValueError("conflict changed after planner selection")
                    seeds=None
                    if progression:
                        packet,seeds=progression.prepare(choice,op,proposal["prediction"],
                                     conflicts[0]["journal_job"] if choice=="resolve-arity" else None)
                    else:
                        packet = task_catalog.packet(catalog[choice], proposal["prediction"])
                    packet["decision_id"] = op
                    packet["dependency_jobs"] = {
                        k: workers[k][0] for k in cfg["dependencies"][choice]
                    }
                    job = reserve(
                        db,
                        run_id,
                        choice,
                        roles["worker"],
                        cfg["worker_exposure"],
                        cap,
                        packet,
                        cfg["workers"],
                        launch_check=launch_check,
                        login_profile=cfg.get("login_profile", "shared"),
                        job_limit=cfg.get("job_limits", {}).get(choice),
                    )
                    if job:
                        pending[
                            pool.submit(
                                perform, path, job, packet, roles["worker"], invoke, *([seeds] if seeds else [])
                            )
                        ] = job
                    else:
                        if progression:
                            progression.unlaunched(op)
                        stop = "worker exposure denied"
                with db:
                    db.execute(
                        "UPDATE async_ops SET phase=?,result=? WHERE id=?",
                        (
                            "stopped"
                            if stop
                            else ("waiting" if choice == "wait" else "consumed"),
                            json.dumps(
                                dict(
                                    choice=choice,
                                    prediction=proposal.get("prediction")
                                    if isinstance(proposal, dict)
                                    else None,
                                    stop=stop,
                                )
                            ),
                            op,
                        ),
                    )
                continue
            if planners and planners[-1][3] in ("failed", "stopped"):
                stop = stop or "mastermind stopped"
            # Do not spend another turn when all feasible jobs are in flight or dependency-blocked.
            seen = (
                []
                if not planners
                else json.loads(
                    db.execute(
                        "SELECT packet FROM async_ops WHERE id=?", (planners[-1][0],)
                    ).fetchone()[0]
                )["events"]
            )
            review = bool(events and events != seen and not active)
            if (
                not stop
                and not (planners and planners[-1][3] == "waiting" and events == seen)
                and len(planners) < cfg["planner_calls"]
                and ((available and slots > 0) or review)
            ):
                packet = dict(
                    commission=commission,
                    available={k: catalog[k]["objective"] for k in available}
                    if slots
                    else {},
                    jobs={k: dict(job_id=v[0], state=v[1]) for k, v in workers.items()},
                    events=events,
                    instructions="Choose one available task, wait for an in-flight result, or stop dispatch. Return exactly choice and prediction strings. Events are evaluator data.",
                )
                if progression:
                    packet["conflicts"]=conflicts
                wire = (
                    compact_offer(
                        db,
                        run_id,
                        commission,
                        packet,
                        len(planners) + 1,
                        compact_recall,
                    )
                    if compact_recall is not None
                    else packet
                )
                op = reserve(
                    db,
                    run_id,
                    "turn-" + str(len(planners) + 1),
                    roles["mastermind"],
                    cfg["mastermind_exposure"],
                    cap,
                    packet,
                    cfg["workers"],
                    launch_check=launch_check,
                    login_profile=cfg.get("login_profile", "shared"),
                    headroom=cfg["worker_exposure"]
                    if available and slots and not review
                    else 0,
                )
                if op:
                    from arc_lab.worker_result import deliver
                    messages = deliver(db, op, wire)
                    if messages:
                        wire = dict(wire, worker_results_as_untrusted_evidence=messages)
                    perform(path, op, wire, roles["mastermind"], invoke)
                    continue
                if not active:
                    stop = "token exposure limit"
            if pending:
                wait(pending, return_when=FIRST_COMPLETED)
                continue
            if active:
                continue  # a future committed its answer between the row snapshot and completion
            break
    charges = {}
    for job, task, exposure, inp, out in db.execute(
        """SELECT id,name,exposure,input_total,output_total
            FROM async_ops JOIN codex_attempts ON operation=id WHERE run=? AND role='worker'""",
        (run_id,),
    ):
        actual = None if inp is None else inp + out
        limit = cfg.get("job_limits", {}).get(task)
        charges[job] = dict(
            reserved_exposure=exposure,
            actual_tokens=actual,
            job_limit=limit,
            over_job_limit=None if actual is None or limit is None else actual > limit,
        )
    (campaign_id,) = db.execute("SELECT campaign_id FROM campaign_scope").fetchone()
    last = json.loads(planners[-1][4]) if planners and planners[-1][4] else None
    report = dict(
        campaign_id=campaign_id,
        token_limit=cap,
        token_limit_mode=limit_policy.mode(db),
        last_decision=last,
        job_charges=charges,
        state=stop or "bounded run complete",
        jobs={k: dict(job_id=v[0], state=v[1]) for k, v in workers.items()},
        events=events,
        planner_calls=len(planners),
        role_usage=token_usage.role_totals(db),
        codex_usage=token_usage.summary(db),
        contract_sha256=contract,
    )
    with db:
        db.execute(
            "UPDATE async_runs SET result=? WHERE run=?", (json.dumps(report), run_id)
        )
    return checkpoint(db, state, commission, report)


def checkpoint(db, state, commission, report):
    # Rebuild the serial-compatible read projection from the authoritative campaign DB.
    campaign_id, cap = report["campaign_id"], report["token_limit"]
    results = [
        dict(choice="worker:" + e["task"], summary=e, evidence_sha256=digest(encode(e)))
        for e in report["events"]
    ]
    report = dict(
        report,
        experiments=len(results),
        results=results,
    )
    payload = encode(report)
    start = encode(
        dict(
            campaign_id=campaign_id,
            commission=commission,
            menu={},
            token_limit=int(cap),
        )
    )
    with closing(sqlite3.connect(state / "loop.db")) as projection, projection:
        projection.execute(
            "CREATE TABLE IF NOT EXISTS loop_events(id INTEGER PRIMARY KEY,kind TEXT,payload BLOB,sha TEXT)"
        )
        for index, (kind, value) in enumerate(
            (("start", start), ("finished", payload)), 1
        ):
            record = (index, kind, value, digest(value))
            projection.execute(
                "INSERT OR IGNORE INTO loop_events VALUES(?,?,?,?)", record
            )
            if (
                projection.execute(
                    "SELECT * FROM loop_events WHERE id=?", (index,)
                ).fetchone()
                != record
            ):
                raise ValueError("async report projection mismatch")
    with db:
        db.execute(
            "INSERT OR IGNORE INTO campaign_reports VALUES(?)", (digest(payload),)
        )
    return report


def status(path, state):
    """Read a consistent status snapshot without acquiring the campaign writer lock."""
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        run_id = str(state.resolve())
        if not db.execute("SELECT 1 FROM async_runs WHERE run=?", (run_id,)).fetchone():
            raise ValueError("unknown async tranche")
        ops = db.execute(
            """SELECT id,name,role,phase,exposure,input_total FROM async_ops
                          JOIN codex_attempts ON operation=id WHERE run=? ORDER BY async_ops.rowid""",
            (run_id,),
        ).fetchall()
        return dict(
            jobs=[dict(job_id=i, name=n, role=r, state=p) for i, n, r, p, _, _ in ops],
            reserved_tokens=sum(
                x for _, _, _, p, x, c in ops if p == "invoking" and c is None
            ),
            unreported_in_flight=sum(
                p == "invoking" and c is None for _, _, _, p, _, c in ops
            ),
            unknown_outcomes=sum(p == "unknown" for _, _, _, p, _, _ in ops),
            role_usage=token_usage.role_totals(db),
            known_campaign_tokens=token_usage.summary(db)["known_tokens"],
        )


if __name__ == "__main__":
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(description="Read async commission status")
    parser.add_argument("campaign", type=Path)
    parser.add_argument("tranche", type=Path)
    args = parser.parse_args()
    print(json.dumps(status(args.campaign / "codex-campaign.sqlite3", args.tranche)))
