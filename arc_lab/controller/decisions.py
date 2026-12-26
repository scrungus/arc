"""Apply structured final actions under the campaign and turn locks."""

from . import agenda, environments, graph, repository, turn_output
from .mcp import operations, registry
from .storage import digest, encode
from .workspace import require


class Conflict(ValueError):
    def __init__(self, reason, ids=()):
        self.ids = sorted(set(ids))
        super().__init__(reason)


def check_sources(db, name, ids, report):
    for key in set(ids):
        require(key < report)
        graph.lookup(db, name, key)


def worker(db, w, report, payload):
    check_sources(db, w["campaign"], payload["sources"], report)
    for source in set(payload["sources"]):
        graph.edge(db, w["campaign"], report, source, "cites")
    finding = payload["finding"]
    if not finding:
        return
    name, op = w["campaign"], w["operation"]
    check_sources(db, name, finding["sources"], report)
    key = finding["existing"]
    if key:
        prior = graph.lookup(db, name, key)
        require(
            prior["kind"] == "finding"
            and prior["author"] == "worker"
            and str(prior["operation"]) == str(op)
        )
    else:
        key = graph.add(
            db,
            name,
            dict(
                kind="finding",
                title=finding["title"],
                body=finding["body"] + "\nLimitations — " + finding["limitations"],
            ),
            "worker",
            op,
        )
    graph.edge(db, name, key, report, "derived_from")
    for source in set(finding["sources"]):
        if source not in (key, report):
            graph.edge(db, name, key, source, "cites")


def arguments(w, item, rank):
    fields = {
        k: v
        for k, v in item.items()
        if v and k not in ("sources", "rationale", "early_escalations", "alternative")
    }
    fields.update(
        priority=1000 - rank,
        reason=item["rationale"]
        + (
            "\nIndependent alternative — " + item["alternative"]
            if item["alternative"]
            else ""
        ),
        links=[dict(target=k, relation="cites") for k in item["sources"]],
        wake_policy=dict(
            batch=str(w["operation"]), early_escalations=item["early_escalations"]
        ),
    )
    if item["experiment"]:
        fields["experiment"] = {
            k: v for k, v in item["experiment"].items() if v is not None
        }
    if item["expected_output"] in ("implementation", "integration"):
        require(item["targets"])
    exact, prefix = repository._scope(w["spec"]["live"]["paths"])
    for path in item["targets"]:
        require(repository._path(path) in exact or path.startswith(prefix))
    registry.check(
        "mastermind",
        "investigations.create",
        dict(fields, request_id=f"{w['operation']}-{rank}"),
    )
    return fields


def validate_current(db, w, c):
    s = w["spec"]
    name = c["name"]
    if (
        c["approved"] != s["revision"]
        or c["intent_epoch"] != s["intent_epoch"]
        or not agenda.current(db, name, s)
        or environments.active(db, name)["epoch"] != s["environment"]["epoch"]
        or not db.execute(
            """SELECT 1 FROM arc_upstream WHERE campaign=%s AND
            research=%s AND observed=%s""",
            (name, s["snapshot"]["base"], s["snapshot"]["main"]),
        ).fetchone()
    ):
        raise Conflict("Approval, goal, environment or base changed")
    changed = db.execute(
        """SELECT n.id FROM arc_node n JOIN arc_cursor cur USING(campaign)
        WHERE n.campaign=%s AND n.id>cur.seen AND n.operation IS DISTINCT FROM %s
        AND (n.author='operator' OR n.kind IN ('evaluation','measurement','acceptance','constraint','method_decision')
        OR n.metadata->>'attention'='requested') ORDER BY n.id DESC LIMIT 16""",
        (name, w["operation"]),
    ).fetchall()
    if changed:
        raise Conflict(
            "Review new evidence before assigning work", [r["id"] for r in changed]
        )


def apply_bundle(db, w, c, report, payload):
    op, name = w["operation"], c["name"]
    assignments = payload["assignments"]
    require(bool(assignments) == (payload["decision"] == "assign"))
    check_sources(db, name, payload["sources"], report)
    for source in set(payload["sources"]):
        graph.edge(db, name, report, source, "cites")
    if not assignments:
        # Immediate tool actions needed by later steps retain their original
        # handoff. Never grant unrelated queued investigations a new parent.
        for row in db.execute(
            """SELECT id FROM arc_node WHERE campaign=%s AND operation=%s
                       AND kind='investigation' AND author='mastermind'""",
            (name, op),
        ):
            graph.edge(db, name, report, row["id"], "authorizes")
        if payload["decision"] == "wait":
            require(
                db.execute(
                    """SELECT 1 FROM arc_work WHERE campaign=%s AND operation<>%s
                AND state NOT IN ('finished','failed')""",
                    (name, op),
                ).fetchone()
            )
        return []
    validate_current(db, w, c)
    require(
        not db.execute(
            """SELECT 1 FROM arc_node WHERE operation=%s AND
           (kind='investigation' OR metadata ? 'upstream_action')""",
            (op,),
        ).fetchone()
    )
    require(
        not any(
            x["kind"] == "goals.review" for x in graph.pending(db, op, "mastermind")
        )
    )
    t = dict(w, role="mastermind")
    outcomes = []
    for rank, item in enumerate(assignments):
        require(
            all(
                i < report
                for i in item["depends_on"]
                + item["combine"]
                + [item["replicates"] or 0]
            )
        )
        args = arguments(w, item, rank)
        check_sources(db, name, item["sources"], report)
        for dep in item["depends_on"]:
            require(
                db.execute(
                    """SELECT 1 FROM arc_frontier WHERE campaign=%s AND id=%s
                AND status IN ('completed','active','queued') AND cancellation IS NULL""",
                    (name, dep),
                ).fetchone()
            )
        outcome, _ = operations.mutate(db, t, "investigations.create", args)
        key = outcome["id"]
        old = graph.lookup(db, name, key)
        existing = str(old["operation"]) != str(op) or any(
            o["id"] == key for o in outcomes
        )
        if not existing:
            # The ranked discovery list can omit active work. Check the complete
            # target set under the campaign lock, including earlier bundle items.
            matches = db.execute(
                """SELECT n.id FROM arc_frontier f JOIN arc_node n USING(campaign,id)
                 WHERE f.campaign=%s AND f.status IN ('active','queued') AND f.cancellation IS NULL
                 AND n.id<>%s AND n.metadata->'targets' ?| %s::text[]""",
                (name, key, item["targets"]),
            ).fetchall()
            overlaps = []
            for match in matches:
                target = match["id"]
                if target > report:
                    if not item["alternative"]:
                        prior = next(
                            i for i, x in enumerate(outcomes, 1) if x["id"] == target
                        )
                        raise Conflict(
                            f"Assignments {prior} and {rank + 1} share targets. Explain the independent alternative or consolidate."
                        )
                elif target not in item["sources"] + item["depends_on"] + [
                    item["replicates"]
                ]:
                    overlaps.append(target)
            if overlaps:
                raise Conflict(
                    "Explain the shared targets and cite the related investigations",
                    overlaps,
                )
        state = db.execute(
            "SELECT status FROM arc_frontier WHERE campaign=%s AND id=%s", (name, key)
        ).fetchone()["status"]
        graph.edge(db, name, report, key, "reuses" if existing else "authorizes")
        outcomes.append(dict(id=key, status=state, reused=existing))
    return outcomes


def settle(db, w, c, role, report, payload):
    """The caller has charged the receipt. Failed bundles roll back only their effects."""
    op, name = w["operation"], c["name"]
    fingerprint = digest(encode(payload))
    previous = db.execute(
        """SELECT metadata FROM arc_node WHERE campaign=%s AND operation=%s
        AND kind='disposition' AND author='controller' AND metadata->>'role'=%s""",
        (name, op, role),
    ).fetchone()
    if previous:
        require(previous["metadata"]["digest"] == fingerprint)
        return previous["metadata"]
    outcome = dict(digest=fingerprint, role=role, status="committed")
    try:
        with db.transaction():
            registry.validate(turn_output.schema(role), payload)
            if role == "worker":
                if payload["finding"]:
                    require(
                        c["approved"] == w["spec"]["revision"]
                        and c["intent_epoch"] == w["spec"]["intent_epoch"]
                    )
                    require(
                        db.execute(
                            """SELECT 1 FROM arc_upstream WHERE campaign=%s AND research=%s""",
                            (name, w["spec"]["snapshot"]["base"]),
                        ).fetchone()
                    )
                worker(db, w, report, payload)
            else:
                outcome["items"] = apply_bundle(db, w, c, report, payload)
                outcome["decision"] = payload["decision"]
    except Conflict as err:
        outcome.update(status="held", reason=str(err), conflicts=err.ids)
    except (TypeError, KeyError, ValueError, AttributeError):
        outcome.update(
            status="rejected",
            reason="Invalid final action, evidence or scope. Inspect the report before continuing.",
        )
    key = graph.node(
        db,
        name,
        "disposition",
        role + " " + outcome["status"],
        outcome.get("reason", ""),
        operation=op,
        author="controller",
        status=outcome["status"],
        metadata=outcome,
    )
    graph.edge(db, name, key, report, "derived_from")
    if outcome["status"] == "held":
        # A repeated unresolved condition must not cause an unbounded series of turns.
        facts = dict(
            reason=outcome["reason"],
            conflicts=outcome["conflicts"],
            base=w["spec"]["snapshot"]["base"],
            approval=c["approved"],
            goal=(w["spec"].get("agenda") or {}).get("revision"),
        )
        prior = db.execute(
            """SELECT 1 FROM arc_node WHERE campaign=%s AND kind='constraint'
            AND metadata->>'conflict_key'=%s AND author='controller' LIMIT 1""",
            (name, digest(encode(facts))),
        ).fetchone()
        if not prior:
            graph.node(
                db,
                name,
                "constraint",
                "Reconsider assignments",
                outcome["reason"] + " " + str(outcome["conflicts"]),
                operation=op,
                author="controller",
                metadata=dict(conflict_key=digest(encode(facts))),
            )
    return outcome
