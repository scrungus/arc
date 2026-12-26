"""Deterministic campaign knowledge. Only the analist interprets evidence."""

from datetime import datetime, timedelta, timezone
import json
import os

from psycopg.types.json import Jsonb

from . import graph
from .mcp import registry
from .storage import digest, encode
from .workspace import require

LEADS = {"hypothesis", "theory", "question", "heuristic", "assertion"}
WARNINGS = {"disputed", "stale"}
LIMIT = 2**63 - 1
CURRENT = """ FROM arc_claim c JOIN arc_claim_revision r USING(campaign,id,revision)
              WHERE c.campaign=%s """


def standard(p):
    k = p.get("knowledge", {})
    require(isinstance(k, dict))
    allowance = p.get("evolution", {}).get("methodology_turns", p.get("turns", LIMIT))
    policy = dict(p, knowledge={"methodology_turns": allowance, **k})
    validate(policy)
    return policy


def validate(p):
    k = p["knowledge"]
    require(isinstance(k, dict))
    require(set(k) <= {"methodology_turns", "rules", "sources", "retention"})
    require(
        type(k.get("methodology_turns")) is int
        and 0 <= k["methodology_turns"] <= LIMIT
    )
    if "methodology_turns" in p.get("evolution", {}):
        require(k["methodology_turns"] == p["evolution"]["methodology_turns"])
    require(
        type(k.get("retention", 10000)) is int
        and 16 <= k.get("retention", 10000) <= 100000
    )
    rules = k.get("rules", {})
    require(isinstance(rules, dict) and rules.keys() <= registry.RULES.keys())
    for key, value in rules.items():
        registry.validate(registry.RULES[key], value)
    sources = k.get("sources", {})
    require(isinstance(sources, dict) and len(sources) <= 64)
    for path, version in sources.items():
        registry.validate(registry.NAME, path)
        registry.validate(registry.NAME, version)


def configured(db, c):
    from . import execution

    row = db.execute(
        "SELECT * FROM arc_campaign WHERE name=%s", (c,)
    ).fetchone()
    require(row)
    if row["mode"] == "subscription":
        return execution.generate(row)
    return standard(dict(row, turns=0, base="unbound"))


def flag_conflicts(db, w, n):
    """Opposite outcomes warrant review. Only the analist can interpret the cause."""
    opposite = {
        "passed": "failed",
        "failed": "passed",
        "counterexample": "no_counterexample",
        "no_counterexample": "counterexample",
    }
    if (
        n["kind"] not in ("measurement", "evaluation")
        or n["status"] not in opposite
        or n["metadata"].get("stale")
    ):
        return
    c = w["campaign"]
    rows = db.execute(
        """SELECT DISTINCT r.id,r.revision FROM arc_edge fresh
        JOIN arc_edge other ON other.campaign=fresh.campaign AND other.target=fresh.target AND other.relation='tests'
        JOIN arc_node prior ON prior.campaign=other.campaign AND prior.id=other.source
        JOIN arc_work old ON old.operation=prior.operation AND old.campaign=prior.campaign
        JOIN arc_claim_revision r ON r.campaign=prior.campaign AND r.data->'evidence_ids' @> jsonb_build_array(prior.id)
        JOIN arc_claim k ON k.campaign=r.campaign AND k.id=r.id AND k.revision=r.revision
        WHERE fresh.campaign=%s AND fresh.source=%s AND fresh.relation='tests'
        AND prior.kind=%s AND prior.author='evaluator' AND prior.status=%s AND old.state='finished'
        AND old.spec->'snapshot'->>'base'=%s AND old.spec->'live'->>'evaluator'=%s
        AND (prior.kind <> 'measurement' OR EXISTS (
            SELECT FROM arc_measurement a JOIN arc_measurement b USING(campaign,method)
            WHERE a.campaign=fresh.campaign AND a.result=fresh.source AND b.result=prior.id))
        AND r.data->>'status'='validated' AND k.challenge IS NULL""",
        (
            c,
            n["id"],
            n["kind"],
            opposite[n["status"]],
            w["spec"]["snapshot"]["base"],
            w["spec"]["live"]["evaluator"],
        ),
    ).fetchall()
    for row in rows:
        apply(
            db,
            c,
            "knowledge.challenge",
            dict(
                id=row["id"],
                expected_revision=row["revision"],
                evidence_ids=[n["id"]],
                reason="A later evaluation of the same implementation returned a different outcome. Compare conditions.",
            ),
            w["spec"]["live"],
            w["spec"]["snapshot"]["base"],
            "controller",
        )


def observe(db, w, source, events):
    """Only callers constructing typed public events can write here."""
    c, spec = w["campaign"], w["spec"]
    n = graph.lookup(db, c, source)
    require(n["operation"] == w["operation"] and n["evidence"])
    flag_conflicts(db, w, n)
    for step, (kind, text) in enumerate(events[:64], 1):
        db.execute(
            """INSERT INTO arc_observation
            (campaign,source,investigation,operation,step,event,summary,base,digest)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
            (
                c,
                source,
                spec.get("plan", {}).get("id"),
                w["operation"],
                step,
                kind,
                text[:160],
                spec["snapshot"]["base"],
                n["evidence"],
            ),
        )
    db.execute(
        """DELETE FROM arc_observation WHERE campaign=%s AND id <=
            (SELECT id FROM arc_observation WHERE campaign=%s ORDER BY id DESC OFFSET %s LIMIT 1)""",
        (c, c, spec["live"]["knowledge"].get("retention", 10000)),
    )


def timeline(db, c, tool, a):
    sql = """SELECT id,source,investigation,operation::text,step,event,summary,base,digest,
           created::text FROM arc_observation WHERE campaign=%s"""
    params = [c]
    if tool == "observations.inspect":
        item = db.execute(
            "SELECT source,step FROM arc_observation WHERE campaign=%s AND id=%s",
            (c, a["id"]),
        ).fetchone()
        if not item:
            return dict(
                items=[], next_before=None, unavailable="expired or inaccessible"
            )
        sql += " AND source=%s AND step BETWEEN %s AND %s ORDER BY step"
        params.extend(
            [
                item["source"],
                item["step"] - a.get("before", 3),
                item["step"] + a.get("after", 3),
            ]
        )
        rows = db.execute(sql, params).fetchall()
        if rows and rows[0]["step"] > max(1, params[2]):
            rows[0]["gap_before"] = True
        return dict(items=rows, next_before=None)
    for name in ("source", "investigation", "base"):
        if name in a:
            sql += f" AND {name}=%s"
            params.append(a[name])
    if "query" in a:
        sql += " AND strpos(lower(event||' '||summary),lower(%s))>0"
        params.append(a["query"])
    sql += " AND id<%s ORDER BY id DESC LIMIT 13"
    rows = db.execute(sql, params + [a.get("before", LIMIT)]).fetchall()
    return dict(items=rows[:12], next_before=rows[11]["id"] if len(rows) > 12 else None)


def evidence(db, c, ids, live, base, after=None):
    """Resolve only controller-issued, independently settled receipts. Never return payloads."""
    runs = {}
    for key in set(ids):
        n = graph.lookup(db, c, key)
        if n["author"] != "evaluator" or n["kind"] not in ("measurement", "evaluation"):
            continue
        w = db.execute(
            """SELECT w.spec->'live'->>'package' AS package,
            w.spec->'snapshot'->>'base' AS base,w.spec->'live'->>'evaluator' AS evaluator,
            w.spec->'live'->'resources' AS resources, w.created, m.result AS measured,
            w.spec->'measurement'->>'size' AS size, w.spec->'measurement'->>'family' AS family, w.spec->'live'->'seed_batches' AS batches,
            m.job_uid AS diagnostic_job,
            m.method,t.tier,r.job_uid,r.result IS NOT NULL AS graded
            FROM arc_work w LEFT JOIN arc_measurement m USING(operation)
            LEFT JOIN arc_method t ON t.campaign=w.campaign AND t.id=m.method
            LEFT JOIN arc_review r ON r.operation=w.operation
            WHERE w.campaign=%s AND w.operation=%s AND w.state='finished'""",
            (c, n["operation"]),
        ).fetchone()
        if (
            not w
            or w["package"] != live.get("package")
            or (w["base"] != base and n["metadata"].get("head") != base)
            or w["evaluator"] != live.get("evaluator")
        ):
            continue
        if after and w["created"] <= datetime.fromisoformat(after):
            continue
        try:
            receipt = graph.artifact(db, c, key)
        except ValueError:
            continue
        run = dict(
            methods=w["evaluator"],
            environments=digest(encode(w["resources"])),
            controls=[],
        )
        if n["kind"] == "measurement":
            if (
                not w["diagnostic_job"]
                or w["measured"] != key
                or w["tier"] not in ("experimental", "validated")
                or n["status"] == "inconclusive"
            ):
                continue
            # Repeating a control or changing a predicate creates no new dataset.
            run.update(
                methods=str(w["method"]), controls=["positive", "negative", "replay"]
            )
            if w["size"] and w["family"]:
                run["datasets"] = w["family"] + "/" + w["size"]
        elif not (
            w["graded"]
            and w["job_uid"]
            and not n["metadata"].get("stale")
            and n["status"] == receipt.get("verdict")
        ):
            continue
        elif (
            w["batches"]
            and isinstance(receipt["evidence"], dict)
            and receipt["evidence"].get("profile") == "batched-measurement"
        ):
            run["seeds"] = frozenset(seed for part in w["batches"] for seed in part)
        runs[str(n["operation"])] = run
    return list(runs.values())


def requirements(policy, plan, runs):
    """Return explicit gaps. Unknown dimensions cannot satisfy a minimum."""

    def distinct(k):
        values = set()
        for run in runs:
            if k in run:
                values.update(run[k] if isinstance(run[k], frozenset) else [run[k]])
        return len(values)

    gaps = []
    for rules in (policy, plan):
        for k in ("executions", "seeds", "datasets", "methods", "environments"):
            actual = len(runs) if k == "executions" else distinct(k)
            if actual < rules.get(k, 0):
                gaps.append(f"{k} {actual}/{rules[k]}")
        for control in rules.get("controls", []):
            if not any(control in r["controls"] for r in runs):
                gaps.append("missing control " + control)
        axis = rules.get("variation")
        if axis and axis != "repeatability" and distinct(axis) < 2:
            gaps.append("no variation in " + axis)
    if not plan.get("variation"):
        gaps.append("precommit a validation plan")
    if len(runs) < 2:
        gaps.append("single-run evidence cannot support generalisation")
    return sorted(set(gaps))


def binding(live):
    return digest(encode([live.get(k) for k in ("package", "evaluator", "knowledge")]))


def current(db, c, key):
    row = db.execute(
        "SELECT r.data,c.pending,c.challenge" + CURRENT + " AND c.id=%s", (c, key)
    ).fetchone()
    require(row)
    return row


def gaps(db, c, d, live, base, seen=None, budget=None):
    if (
        "knowledge" not in live
        or d["binding"] != binding(live)
        or (d["base"] != base and d["type"] not in ("fact", "constraint"))
    ):
        return ["scope or policy changed"]
    if seen is None:
        seen = set()
    if budget is None:
        budget = [24]
    budget[0] -= 1
    if d["id"] in seen or budget[0] < 0:
        return ["dependency cycle or traversal limit"]
    seen.add(d["id"])
    errors = []
    for key, rev in d["dependencies"].items():
        dep = current(db, c, int(key))["data"]
        if (
            dep.get("endorsed_revision") != rev
            or dep["status"] != "validated"
            or gaps(db, c, dep, live, base, seen.copy(), budget)
        ):
            errors.append("recheck dependency " + key)
    kind = d["type"]
    if kind in LEADS:
        errors.append("research lead only")
    elif kind in ("fact", "constraint"):
        if not d.get("source") or live["knowledge"].get("sources", {}).get(
            d["source"]
        ) != d.get("source_version"):
            errors.append("approved versioned source required")
    elif kind == "observation":
        if not db.execute(
            "SELECT 1 FROM arc_observation WHERE campaign=%s AND source=ANY(%s) LIMIT 1",
            (c, d["evidence_ids"]),
        ).fetchone():
            errors.append("settled observation required")
    else:
        plan = d.get("plan", {})
        runs = evidence(db, c, d["evidence_ids"], live, base, plan.get("after"))
        if kind == "finding":
            errors.extend(requirements(live["knowledge"].get("rules", {}), plan, runs))
        elif len(runs) != 1:
            errors.append("one eligible run required")
    return errors


def present(db, c, row, live, base, detail=False):
    d = row["data"].copy()
    if detail or d["status"] == "validated":
        d["unmet"] = gaps(db, c, d, live, base)
        if d["status"] == "validated" and d["unmet"]:
            d["status"] = "stale"
    d["group"] = (
        "current"
        if d["status"] == "validated"
        else (
            "warnings"
            if d["status"] in WARNINGS
            else "history" if d["status"] == "withdrawn" else "leads"
        )
    )
    d["review"] = d["group"] != "history" and bool(
        (d["group"] == "leads" and (d["type"] not in LEADS or d["author"] == "import"))
        or row["challenge"]
        or row["pending"]
        or d["status"] in WARNINGS
        or (
            d.get("due")
            and datetime.fromisoformat(d["due"]) <= datetime.now(timezone.utc)
        )
    )
    if detail:
        if row["pending"]:
            row["pending"]["unmet"] = gaps(db, c, row["pending"], live, base)
        d.update(pending=row["pending"], challenge=row["challenge"])
    return d


def search(db, c, a, live, base, focus=None):
    sql = "SELECT r.data,c.pending,c.challenge" + CURRENT + " AND c.id<%s"
    params = [c, a.get("before", LIMIT)]
    if a.get("origin") == "research":
        sql += """ AND (r.data->>'author'<>'import' OR r.data->>'status' IN ('disputed','validated','withdrawn'))"""
    elif a.get("origin") == "import":
        sql += " AND r.data->>'author'='import'"
    for key in ("subject", "type"):
        if key in a:
            sql += f" AND r.data->>'{key}'=%s"
            params.append(a[key])
    if "query" in a:
        sql += " AND to_tsvector('simple',(r.data->>'subject')||' '||(r.data->>'claim')) @@ plainto_tsquery('simple',%s)"
        params.append(a["query"])
    if "related" in a:
        other = current(db, c, a["related"])["data"]
        sql += """ AND c.id<>%s AND (r.data->>'subject'=%s OR (r.data->'dependencies') ? %s
                OR EXISTS (
                    SELECT 1 FROM arc_edge e JOIN arc_edge match ON
                      e.campaign=match.campaign AND e.target=match.target AND e.relation=match.relation
                    WHERE e.campaign=c.campaign AND e.source=ANY(%s) AND e.relation IN ('tests','uses','investigates')
                    AND r.data->'evidence_ids' @> jsonb_build_array(match.source))
                OR c.id=ANY(%s) OR EXISTS (SELECT 1 FROM jsonb_array_elements_text(r.data->'evidence_ids') v WHERE v=ANY(%s)))"""
        params.extend(
            [
                other["id"],
                other["subject"],
                str(other["id"]),
                other["evidence_ids"],
                list(map(int, other["dependencies"])),
                list(map(str, other["evidence_ids"])),
            ]
        )
    if a.get("status") not in (None, "stale", "validated"):
        sql += " AND r.data->>'status'=%s"
        params.append(a["status"])
    elif a.get("status"):
        sql += " AND r.data->>'status'='validated'"
    else:
        sql += " AND r.data->>'status'<>'withdrawn'"
    if focus is not None:
        # A directly commissioned review must survive a long unrelated history.
        sql += """ ORDER BY (c.id=ANY(%s)) DESC,
            (tsvector_to_array(to_tsvector('simple',(r.data->>'subject')||' '||(r.data->>'claim')))
              && tsvector_to_array(to_tsvector('simple',%s))) DESC,
            (c.challenge IS NOT NULL OR c.pending IS NOT NULL OR (r.data->>'due')::timestamptz<=now()) DESC NULLS LAST,
            (r.data->>'status' IN ('disputed','stale')) DESC,
            (r.data->>'type'='constraint') DESC, c.id DESC LIMIT 25"""
        params.extend(focus)
    else:
        sql += " ORDER BY c.id DESC LIMIT 13"

    def candidates():
        # The effective status can change with the base and evidence. Page
        # through filtered candidates until a full page of matches is found.
        while True:
            rows = db.execute(sql, params).fetchall()
            yield from rows
            if focus is not None or len(rows) < 13:
                return
            params[1] = rows[-1]["data"]["id"]

    result = []
    size = 24 if focus is not None else 12
    for row in candidates():
        d = present(db, c, row, live, base)
        if (
            (a.get("queue") == "review" and not d["review"])
            or a.get("status", d["status"]) != d["status"]
            or (d["group"] == "history" and "status" not in a)
        ):
            continue
        if len(result) == size:
            return dict(
                items=result, next_before=result[-1]["id"] if focus is None else None
            )
        result.append(
            dict(
                id=d["id"],
                revision=d["revision"],
                type=d["type"],
                subject=d["subject"],
                claim=d["claim"][:180],
                status=d["status"],
                group=d["group"],
                review=d["review"],
                dependencies=d["dependencies"],
                conditions=d["conditions"][:100],
            )
        )
    return dict(items=result, next_before=None)


def read(db, c, tool, a, live, base):
    if tool.startswith("observations."):
        return timeline(db, c, tool, a)
    if tool == "knowledge.search":
        return search(db, c, a, live, base)
    row = current(db, c, a["id"])
    if a.get("revision", row["data"]["revision"]) != row["data"]["revision"]:
        old = db.execute(
            "SELECT data FROM arc_claim_revision WHERE campaign=%s AND id=%s AND revision=%s",
            (c, a["id"], a["revision"]),
        ).fetchone()
        require(old)
        return dict(record=dict(old["data"], group="history"))
    d = present(db, c, row, live, base, True)
    d["history"] = db.execute(
        """SELECT revision,action,author,report,created::text,details->>'reason' AS reason
        FROM arc_claim_event WHERE campaign=%s AND id=%s ORDER BY seq DESC LIMIT 8""",
        (c, a["id"]),
    ).fetchall()
    return dict(record=d)


def propose(db, c, key, a, live, base, author):
    ids = sorted(set(a["evidence_ids"]))
    deps = {}
    for ref in a.get("dependencies", []):
        require(ref != key)
        dependency = current(db, c, ref)["data"]
        deps[str(ref)] = dependency.get("endorsed_revision", dependency["revision"])
    d = dict(
        id=key,
        subject=a["subject"],
        claim=a["claim"],
        conditions=a["conditions"],
        type=a["type"],
        author=author,
        evidence_ids=ids,
        dependencies=deps,
        base=base,
        binding=binding(live),
        status="proposed",
    )
    if "source" in a:
        versions = live["knowledge"].get("sources", {})
        require(a["source"] in versions)
        d.update(source=a["source"], source_version=versions[a["source"]])
    if "review_days" in a:
        d["review_days"] = a["review_days"]
        d["due"] = (
            datetime.now(timezone.utc) + timedelta(days=a["review_days"])
        ).isoformat()
    if d.get("source") or any(graph.lookup(db, c, ref)["evidence"] for ref in ids):
        d["status"] = "supported"
    if d["type"] == "finding":
        runs = evidence(db, c, ids, live, base)
        rules = live["knowledge"].get("rules", {})
        if not requirements(rules, rules, runs):
            d["status"] = "corroborated"
    return d


def prepare(db, c, tool, a, live, base, author):
    """Re-run on settlement under the campaign lock. No effects during MCP staging."""
    require("knowledge" in live)
    for ref in a.get("evidence_ids", []):
        require(graph.lookup(db, c, ref)["kind"] != "knowledge_ref")
    if tool == "knowledge.propose_update":
        key = a.get("target_id")
        require(("expected_revision" in a) == bool(key))
        proposal = propose(db, c, key, a, live, base, author)
        if not key:
            return dict(data=proposal, pending=None, challenge=None), []
    else:
        key = a["id"]
    row = current(db, c, key)
    d = row["data"]
    require(d["revision"] == a["expected_revision"] and d["status"] != "withdrawn")
    if tool == "knowledge.propose_update":
        require(not row["pending"])
        row["pending"] = proposal
    elif tool == "knowledge.challenge":
        row["challenge"] = dict(
            reason=a["reason"],
            author=author,
            evidence_ids=a.get("evidence_ids", []),
            suggested_test=a.get("suggested_test"),
        )
    else:
        require(author == "analist")
        target = row["pending"] or d
        if tool == "knowledge.plan_validation":
            require(a["executions"] > 1)
            require(
                target["type"] == "finding"
                and target["base"] == base
                and target["binding"] == binding(live)
            )
            plan = {k: v for k, v in a.items() if k in registry.RULES}
            minimum = live["knowledge"].get("rules", {})
            for field in ("executions", "seeds", "datasets", "methods", "environments"):
                require(plan.get(field, minimum.get(field, 0)) >= minimum.get(field, 0))
            plan["after"] = (
                db.execute("SELECT clock_timestamp() AS t").fetchone()["t"].isoformat()
            )
            if target["status"] == "validated":
                row["pending"] = target = dict(target, status="proposed")
            target["plan"] = plan
        else:
            require(tool == "knowledge.review")
            action = a["decision"]
            if action == "validate":
                if a["evidence_ids"]:
                    target["evidence_ids"] = sorted(set(a["evidence_ids"]))
                unmet = gaps(db, c, target, live, base)
                if unmet:
                    return row, unmet
                target["status"] = "validated"
                target["endorsed_revision"] = a["expected_revision"] + 1
                if target.get("review_days"):
                    target["due"] = (
                        datetime.now(timezone.utc)
                        + timedelta(days=target["review_days"])
                    ).isoformat()
                row.update(data=target, pending=None, challenge=None)
            elif action == "dispute":
                d["status"] = "disputed"
                row["challenge"] = dict(
                    reason=a["reason"], author=author, evidence_ids=a["evidence_ids"]
                )
            elif action == "reject" and row["pending"]:
                row["pending"] = None
            elif action in ("withdraw", "reject"):
                require(action == "withdraw" or d["status"] != "validated")
                d["status"] = "withdrawn"
                row.update(pending=None, challenge=None)
            else:
                row["challenge"] = dict(
                    reason=a["reason"], author=author, evidence_ids=a["evidence_ids"]
                )
    return row, []


def apply(db, c, tool, a, live, base, author, report=None):
    row, unmet = prepare(db, c, tool, a, live, base, author)
    require(not unmet)
    d = row["data"]
    if not d["id"]:
        d["id"] = graph.node(
            db, c, "knowledge_ref", "Knowledge proposal", "", author=author
        )
        db.execute("INSERT INTO arc_claim(campaign,id) VALUES (%s,%s)", (c, d["id"]))
    key = d["id"]
    revision = a.get("expected_revision", 0) + 1
    d["revision"] = revision
    require(
        db.execute(
            """UPDATE arc_claim SET revision=%s,pending=%s,challenge=%s
        WHERE campaign=%s AND id=%s AND revision=%s RETURNING id""",
            (
                revision,
                Jsonb(row["pending"]) if row["pending"] else None,
                Jsonb(row["challenge"]) if row["challenge"] else None,
                c,
                key,
                revision - 1,
            ),
        ).fetchone()
    )
    db.execute(
        "INSERT INTO arc_claim_revision(campaign,id,revision,data) VALUES (%s,%s,%s,%s)",
        (c, key, revision, Jsonb(d)),
    )
    db.execute(
        """INSERT INTO arc_claim_event(campaign,id,revision,author,report,action,details)
      VALUES (%s,%s,%s,%s,%s,%s,%s)""",
        (c, key, revision, author, report, a.get("decision", tool), Jsonb(a)),
    )
    if report:
        graph.edge(db, c, key, report, "derived_from")
    if (author == "operator" and revision > 1) or tool == "knowledge.challenge":
        event = graph.node(
            db,
            c,
            "control",
            "Knowledge review requested",
            f"Review claim {key} revision {revision}",
            metadata={"challenge": key} if tool == "knowledge.challenge" else {},
            author=author,
        )
        graph.edge(db, c, event, key, "reviews")
    return key


def stage(db, t, tool, a):
    spec = t["spec"]
    require(not spec.get("integration"))
    author = registry.profile(t["role"], spec)
    _, unmet = prepare(
        db, t["campaign"], tool, a, spec["live"], spec["snapshot"]["base"], author
    )
    if unmet:
        return dict(status="requirements_unmet", unmet=unmet), None
    return dict(status="pending settlement"), dict(kind="knowledge", tool=tool, args=a)


def settle(db, w, role, report, result):
    spec, c = w["spec"], w["campaign"]
    if spec.get("integration"):
        return
    profile = registry.profile(role, spec)
    author = profile
    # Capture only fixed event names and dispositions. Never index arguments,
    # command output, evaluator bodies, secrets or restricted filenames.
    calls = db.execute(
        """SELECT tool,failed FROM arc_mcp_call m JOIN arc_workspace s USING(attempt)
        WHERE s.operation=%s AND s.role=%s AND s.state='collected' AND tool=ANY(%s)
        ORDER BY ordinal LIMIT 65""",
        (w["operation"], role, list(registry.TOOLS)),
    ).fetchall()
    events = [
        ("tool", r["tool"] + (" failed" if r["failed"] else " completed"))
        for r in calls
    ]
    # The runner only retains the last 64 activity events. Never copy text.
    activity = result.get("log")
    if isinstance(activity, list):
        if len(activity) >= 64:
            events.append(("gap", "Earlier activity may be unavailable"))
        for item in activity[-64:]:
            if not isinstance(item, dict):
                continue
            if (
                item.get("type") == "command_execution"
                and type(item.get("exit_code")) is int
            ):
                events.append(
                    (
                        "command",
                        (
                            "Command exited successfully"
                            if item["exit_code"] == 0
                            else "Command returned a nonzero exit code"
                        ),
                    )
                )
            elif item.get("type") == "file_change":
                events.append(("workspace", "File change recorded"))
    if len(events) > 64:
        events = events[:63] + [("gap", "Additional events omitted")]
    observe(db, w, report, events or [("turn", author + " report settled")])
    for item in graph.pending(db, w["operation"], role):
        if item.get("kind") != "knowledge":
            continue
        try:
            with db.transaction():
                registry.check(
                    profile, item["tool"], dict(item["args"], request_id="settle")
                )
                apply(
                    db,
                    c,
                    item["tool"],
                    item["args"],
                    spec["live"],
                    spec["snapshot"]["base"],
                    author,
                    report,
                )
        except (ValueError, KeyError, TypeError):
            graph.node(
                db,
                c,
                "diagnostic",
                "Knowledge request declined",
                item["tool"] + " failed settlement checks.",
                operation=w["operation"],
                author="controller",
            )


def dashboard_scope(db, c):
    live = configured(db, c)
    row = db.execute(
        "SELECT research FROM arc_upstream WHERE campaign=%s", (c,)
    ).fetchone()
    return live, (row and row["research"]) or live.get("base")


def operator(db, c, data):
    live, base = dashboard_scope(db, c)
    tool = data["action"]
    a = dict(data["args"], reason="Operator requested review" if tool == "knowledge.challenge" else "Operator proposal")
    require(
        tool in ("knowledge.challenge", "knowledge.propose_update")
        and "request_id" not in a
    )
    registry.check("worker", tool, dict(a, request_id=data["request"]))
    return apply(db, c, tool, a, live, base, "operator")


def dashboard(db, args):
    tool = args["tool"]
    a = {
        k: (
            int(v)
            if k
            in (
                "id",
                "related",
                "source",
                "investigation",
                "revision",
                "before",
                "after",
            )
            else v
        )
        for k, v in args.items()
        if k not in ("tool", "campaign")
    }
    require(
        tool.startswith(("knowledge.", "observations."))
        and not registry.check("worker", tool, a)
    )
    c = args["campaign"]
    live, base = dashboard_scope(db, c)
    return read(db, c, tool, a, live, base)


def context(db, c, spec, focus=None):
    page = graph.context(db, c, focus)
    live = spec["live"]
    if "knowledge" not in live:
        return page
    plan = spec.get("plan", {})
    text = " ".join([live["objective"], plan.get("title", ""), *live["paths"]])
    links = [e["target"] for e in page["edges"] if e["source"] == focus]
    if not focus:
        text += " " + " ".join(n["title"] for n in page["frontier"][:5])
    items = search(db, c, {}, live, spec["snapshot"]["base"], (links, text[:2000]))[
        "items"
    ]
    analist = spec.get("methodology") == "analist"
    selected = []

    def priority(d):
        return (
            d["id"] not in links,
            not (d["review"] or d["group"] == "warnings"),
            d["type"] != "constraint",
        )

    for d in sorted(items, key=priority):
        if d["group"] == "leads" and not analist and focus:
            continue
        entry = {
            k: d[k]
            for k in (
                "id",
                "revision",
                "group",
                "subject",
                "status",
                "review",
                "conditions",
                "claim",
            )
        }
        entry["matched"] = (
            "linked" if d["id"] in links else "review" if d["review"] else "campaign"
        )
        if len(encode(selected + [entry])) <= 2048:
            selected.append(entry)
        if len(selected) == 5:
            break
    if analist or not focus:
        from . import briefing

        page["awaiting_assessment"] = briefing.pending(db, c)
    # A bounded relevance search can return no matches even on a populated campaign.
    sources = db.execute(
        """SELECT EXISTS (SELECT FROM arc_claim WHERE campaign=%s) AS has_claims,
                  EXISTS (SELECT FROM arc_observation WHERE campaign=%s) AS has_observations""",
        (c, c),
    ).fetchone()
    page.update(sources)
    page["knowledge"] = selected
    return page
