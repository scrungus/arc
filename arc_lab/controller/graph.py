"""Campaign-scoped research ledger. Call writers inside the campaign transaction."""

import json
import re
import uuid

from psycopg.types.json import Jsonb

from . import analytics, recall
from .storage import audit, digest, encode, store


def node(
    db,
    campaign,
    kind,
    title,
    body,
    *,
    author,
    operation=None,
    confidence="interpretation",
    status="recorded",
    evidence=None,
    metadata=None,
):
    return db.execute(
        """INSERT INTO arc_node(campaign,kind,title,body,author,operation,confidence,status,evidence,metadata)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        (
            campaign,
            kind,
            title,
            body,
            author,
            operation,
            confidence,
            status,
            evidence,
            Jsonb(metadata or {}),
        ),
    ).fetchone()["id"]


def edge(db, campaign, source, target, relation):
    if not isinstance(relation, str) or not re.fullmatch("[a-z][a-z_]{0,47}", relation):
        raise ValueError("invalid relation")
    db.execute(
        """INSERT INTO arc_edge VALUES (%s,%s,%s,%s)
                  ON CONFLICT DO NOTHING""",
        (campaign, source, target, relation),
    )


def lookup(db, campaign, key):
    if type(key) is not int or not 0 < key < 2**63:
        raise ValueError("invalid node id")
    item = db.execute(
        "SELECT * FROM arc_node WHERE campaign=%s AND id=%s", (campaign, key)
    ).fetchone()
    if item is None:
        raise ValueError("unknown node")
    return item


def add(
    db, campaign, item, author, op=None, parent=None, *, signal=None, experiment=None
):
    """Only proposals enter here. Reserved assertions have separate trusted paths."""
    kind = item["kind"]
    if not re.fullmatch("[a-z][a-z_]{0,47}", kind) or kind in (
        "briefing",
        "disposition",
        "knowledge_ref",
        "knowledge_source",
        "evaluation",
        "implementation",
        "acceptance",
        "measurement",
        "evaluator_version",
        "measurement_request",
        "method_proposal",
        "method_decision",
        "receipt",
        "control",
        "report",
        "objective",
        "conclusion",
        "diagnostic",
        "batch_complete",
        "citation",
    ):
        raise ValueError("reserved or invalid kind")
    title = item["title"].strip()
    body = item.get("body", "").strip()
    if not title or len(title) > 300 or len(body) > 64000:
        raise ValueError("invalid research text")
    meta = {}
    for field in ("lineage", "replicates"):
        if item.get(field) is not None:
            target = lookup(db, campaign, item[field])
            if field == "lineage" and target["kind"] != "implementation":
                raise ValueError("not an implementation")
            if field == "replicates" and target["kind"] != "investigation":
                raise ValueError("not an investigation")
            meta[field] = target["id"]
    if kind == "investigation":
        from .mcp import registry

        for field in (
            "targets",
            "expected_output",
            "experiment",
            "wake_policy",
            "depends_on",
            "environment_requirements",
        ):
            if field in item:
                if author != "mastermind":
                    raise ValueError("director only")
                registry.validate(
                    registry.TOOLS["investigations.create"][2]["inputSchema"][
                        "properties"
                    ][field],
                    item[field],
                )
                meta[field] = (
                    item[field]
                    if not isinstance(item[field], list)
                    else sorted(set(item[field]))
                )
        if meta.get("expected_output") == "replication" and not (
            meta.get("replicates") and item.get("reason")
        ):
            raise ValueError(
                "identify the original investigation and replication rationale"
            )
        if meta.get("expected_output") == "integration" and not item.get("combine"):
            raise ValueError("identify retained implementations")
        for ref in meta.get("depends_on", []):
            if lookup(db, campaign, ref)["kind"] != "investigation":
                raise ValueError("invalid dependency")
        if item.get("artifact_ids") and author == "mastermind":
            meta["artifact_ids"] = sorted(set(item["artifact_ids"]))
        parents = item.get("combine", [])
        if not isinstance(parents, list) or len(parents) > 16:
            raise ValueError("invalid lineage list")
        if parents:
            for key in parents:
                if lookup(db, campaign, key)["kind"] != "implementation":
                    raise ValueError("expected an implementation")
            meta["combine"] = sorted(set(parents))
        priority = item.get("priority", 0)
        if type(priority) is not int or abs(priority) > 1000:
            raise ValueError("priority must be between -1000 and 1000")
        normalized = " ".join((title + " " + body).casefold().split())
        fingerprint = digest(
            encode(
                [
                    normalized,
                    {k: v for k, v in meta.items() if k != "wake_policy"},
                    str(op or uuid.uuid4()) if "replicates" in meta else None,
                ]
            )
        )
        if experiment:
            meta["experiment_digest"] = experiment
            if not meta.get("replicates"):
                fingerprint = experiment
        # Preserve historical fingerprints for the imported first goal.
        owner = db.execute(
            "SELECT focus FROM arc_agenda WHERE campaign=%s", (campaign,)
        ).fetchone()
        if owner and not owner["focus"]:
            raise ValueError("select a goal before queueing work")
        if owner and owner["focus"] != 1:
            fingerprint = digest(encode([owner["focus"], fingerprint]))
        existing = db.execute(
            "SELECT id FROM arc_frontier WHERE campaign=%s AND fingerprint=%s",
            (campaign, fingerprint),
        ).fetchone()
        if existing:
            return existing["id"]
    confidence = (
        "guidance"
        if author == "operator"
        else (
            "speculation"
            if kind in ("hypothesis", "question", "investigation")
            else "interpretation"
        )
    )
    key = node(
        db,
        campaign,
        kind,
        title,
        body,
        author=author,
        operation=op,
        confidence=confidence,
        status=(
            "provisional"
            if signal
            else "open" if kind in ("hypothesis", "question") else "recorded"
        ),
        metadata=signal or meta,
    )
    if kind == "investigation":
        db.execute(
            """INSERT INTO arc_frontier(campaign,id,status,priority,reason,fingerprint,environment_requirements,goal)
                   VALUES (%s,%s,'queued',%s,%s,%s,%s,%s)""",
            (
                campaign,
                key,
                priority,
                str(item.get("reason") or body)[:4000],
                fingerprint,
                Jsonb(meta.get("environment_requirements", [])),
                owner["focus"] if owner else None,
            ),
        )
    if parent:
        edge(db, campaign, key, parent, "derived_from")
    for field, target in meta.items():
        if field == "depends_on":
            for dependency in target:
                edge(db, campaign, key, dependency, "depends_on")
            continue
        if field in (
            "artifact_ids",
            "experiment",
            "experiment_digest",
            "targets",
            "expected_output",
            "wake_policy",
            "environment_requirements",
        ):
            continue
        if field == "combine":
            for implementation in target:
                edge(db, campaign, key, implementation, "combines")
            continue
        edge(
            db,
            campaign,
            key,
            target,
            "continues" if field == "lineage" else "reproduces",
        )
    for link in item.get("links", []):
        if link["relation"] == "depends_on" and (
            kind != "investigation"
            or link["target"] >= key
            or lookup(db, campaign, link["target"])["kind"] != "investigation"
        ):
            raise ValueError("dependencies must reference prior investigations")
        edge(
            db,
            campaign,
            key,
            lookup(db, campaign, link["target"])["id"],
            link["relation"],
        )
    return key


def command(db, data, source):
    campaign = data["campaign"]
    action = data["action"]
    request = str(uuid.UUID(data["request"]))
    with db.transaction():
        if not db.execute(
            "SELECT name FROM arc_campaign WHERE name=%s FOR UPDATE", (campaign,)
        ).fetchone():
            raise ValueError("unknown campaign")
        old = db.execute(
            "SELECT campaign,changes FROM arc_audit WHERE request=%s", (request,)
        ).fetchone()
        if old:
            if old["campaign"] != campaign or old["changes"].get("input") != data:
                raise ValueError("request already used")
            return old["changes"]["result"]
        reason = data.get("body", "").strip()
        if action in ("guidance", "hypothesis", "investigation") and not reason:
            raise ValueError("details required")
        changes = {}
        if action == "goals.apply":
            from . import agenda

            row = db.execute(
                "SELECT revision,desired FROM arc_campaign WHERE name=%s", (campaign,)
            ).fetchone()
            if (
                row["revision"] != data["campaign_revision"]
                or row["desired"] == "stopped"
            ):
                raise ValueError("Campaign changed. Review the goal edit.")
            result = agenda.apply(db, campaign, data, request)
            audit(
                db,
                request,
                campaign,
                action,
                source,
                reason,
                dict(input=data, result=result),
            )
            return result
        if action in ("knowledge.propose_update", "knowledge.challenge"):
            from . import knowledge

            key = knowledge.operator(db, campaign, data)
        elif action in ("guidance", "hypothesis", "investigation"):
            key = add(db, campaign, dict(data, kind=action), "operator")
        elif action in ("pause", "resume", "prioritize"):
            key = int(data["node"])
            status = {"pause": "paused", "resume": "queued"}.get(action)
            priority = int(data["priority"]) if action == "prioritize" else None
            if priority is not None and abs(priority) > 1000:
                raise ValueError("priority must be between -1000 and 1000")
            prior = db.execute(
                """SELECT status,priority,revision FROM arc_frontier
                WHERE campaign=%s AND id=%s FOR UPDATE""",
                (campaign, key),
            ).fetchone()
            if (
                not prior
                or type(data.get("revision")) is not int
                or prior["revision"] != data["revision"]
                or prior["status"] not in ("paused", "queued")
                or (status and prior["status"] == status)
            ):
                raise ValueError("direction changed, refresh before retry")
            current = db.execute(
                """UPDATE arc_frontier SET revision=revision+1,status=coalesce(%s,status),
                priority=coalesce(%s,priority) WHERE campaign=%s AND id=%s
                RETURNING status,priority,revision""",
                (status, priority, campaign, key),
            ).fetchone()
            changes = dict(before=prior, after=current)
            event = node(
                db,
                campaign,
                "control",
                action,
                f"Operator requested {action} for direction {key}",
                author="operator",
                confidence="guidance",
            )
            edge(db, campaign, event, key, "controls")
        else:
            raise ValueError("invalid research action")
        result = {"id": key}
        audit(
            db,
            request,
            campaign,
            action,
            source,
            reason,
            dict(input=data, result=result, **changes),
        )
        return result


def view(
    db,
    campaign,
    q="",
    node=None,
    before=None,
    limit=50,
    *,
    dashboard=True,
    frontier_offset=0,
    activity=False,
):
    c = db.execute(
        "SELECT config,budget,spent,ceiling,unknowns FROM arc_campaign WHERE name=%s",
        (campaign,),
    ).fetchone()
    if not c:
        raise ValueError("unknown campaign")
    where = "campaign=%s"
    args = [campaign]
    if activity and not node and not q:
        where += " AND kind NOT IN ('knowledge_ref','knowledge_source')"
    if before:
        where += " AND id<%s"
        args.append(int(before))
    if q:
        where += " AND to_tsvector('simple',title || ' ' || body) @@ plainto_tsquery('simple',%s)"
        args.append(q[:500])
    if node:
        key = int(node)
        lookup(db, campaign, key)
        where += """ AND id IN (SELECT target FROM arc_edge WHERE campaign=%s AND source=%s
            UNION SELECT source FROM arc_edge WHERE campaign=%s AND target=%s UNION SELECT %s)"""
        args.extend([campaign, key, campaign, key, key])
    rows = db.execute(
        "SELECT * FROM arc_node WHERE " + where + " ORDER BY id DESC LIMIT %s",
        (*args, limit + 1),
    ).fetchall()
    more = len(rows) > limit
    rows = rows[:limit]
    if node and not any(x["id"] == key for x in rows):
        rows.append(lookup(db, campaign, key))
    ids = [n["id"] for n in rows]
    edges = db.execute(
        """SELECT source,target,relation FROM arc_edge WHERE campaign=%s
        AND source=ANY(%s) AND target=ANY(%s)""",
        (campaign, ids, ids),
    ).fetchall()
    frontier = db.execute(
        """SELECT f.id,n.title,n.body,f.status,f.priority,f.reason,f.operation,f.revision,
        f.goal,(SELECT g.title FROM arc_goal g WHERE g.campaign=f.campaign AND g.id=f.goal) AS goal_title,
        n.author, t.purpose AS assignment,
        (SELECT jsonb_build_object('id',r.id,'kind',r.kind,'title',r.title,'status',r.status)
         FROM arc_node r WHERE r.operation=f.operation AND r.campaign=f.campaign
         AND r.kind IN ('report','evaluation','acceptance','finding') ORDER BY r.id DESC LIMIT 1) AS outcome,
        f.cancellation,w.lane='grade' AND f.status='active' AS awaiting_grade,
        ARRAY(SELECT d.id FROM arc_edge e JOIN arc_frontier d ON d.id=e.target
          WHERE e.source=f.id AND e.relation='depends_on' AND d.status<>'completed' ORDER BY d.id) AS blocked_by
        FROM arc_frontier f JOIN arc_node n USING(campaign,id)
        LEFT JOIN arc_work w ON w.operation=f.operation LEFT JOIN arc_method_task t ON t.campaign=f.campaign AND t.investigation=f.id WHERE f.campaign=%s
        ORDER BY (f.status='active') DESC,(f.status='queued') DESC,f.priority DESC,f.id DESC LIMIT 101 OFFSET %s""",
        (campaign, int(frontier_offset)),
    ).fetchall()
    summary = db.execute(
        "SELECT body FROM arc_node WHERE campaign=%s AND kind='summary' ORDER BY id DESC LIMIT 1",
        (campaign,),
    ).fetchone()
    compute = db.execute(
        """SELECT sum(cpu_ns)::bigint AS cpu_ns,sum(wall_ms)::bigint AS wall_ms,
        count(*) FILTER(WHERE cpu_ns IS NOT NULL) AS cpu_samples FROM arc_compute
        JOIN arc_work USING(operation) WHERE campaign=%s""",
        (campaign,),
    ).fetchone()
    extra = {}
    if dashboard:
        from . import briefing

        extra["awaiting_assessment"] = briefing.pending(db, campaign)
        extra["profiles"] = analytics.profiles(db, campaign)
        # Turn settlement timestamps are reliable only for native work.
        # Count each receipt once regardless of the number of graph nodes.
        extra["week"] = db.execute(
            """WITH days AS (
                 SELECT (now() AT TIME ZONE 'UTC')::date - i AS day
                 FROM generate_series(0,6) i
               ), usage AS (
                 SELECT (t.updated AT TIME ZONE 'UTC')::date AS day,
                   sum(u.tokens)::bigint AS tokens,
                   count(*) FILTER (WHERE t.state='unknown') AS unresolved,
                   count(u.tokens) AS receipts
                 FROM arc_turn t JOIN arc_work w USING(operation)
                 LEFT JOIN arc_usage u ON u.campaign=w.campaign
                   AND u.operation=t.operation::text||':'||t.role
                 WHERE w.campaign=%s AND t.updated>=now()-interval '7 days'
                 GROUP BY 1
               ), progress AS (
                 SELECT (created AT TIME ZONE 'UTC')::date AS day,
                   count(*) FILTER (WHERE kind='evaluation') AS evaluations,
                   count(*) FILTER (WHERE kind='acceptance') AS accepted
                 FROM arc_node WHERE campaign=%s AND created>=now()-interval '7 days'
                 GROUP BY 1
               )
               SELECT day::text, coalesce(tokens,0) AS tokens,
                 coalesce(receipts,0) AS receipts, coalesce(unresolved,0) AS unresolved,
                 coalesce(evaluations,0) AS evaluations, coalesce(accepted,0) AS accepted
               FROM days LEFT JOIN usage USING(day) LEFT JOIN progress USING(day)
               ORDER BY day""",
            (campaign, campaign),
        ).fetchall()
        # Keep published artifacts reachable across search and page boundaries.
        operations = list({row["operation"] for row in rows if row["operation"]})
        if operations:
            analytics.attach(db, campaign, operations, rows)
            related = {}
            for ref in db.execute(
                """SELECT id,operation,kind FROM arc_node
                   WHERE campaign=%s AND operation=ANY(%s)
                   AND kind IN ('evaluation','implementation','citation')
                   AND evidence IS NOT NULL ORDER BY id""",
                (campaign, operations),
            ):
                related.setdefault(ref["operation"], []).append(
                    {"id": ref["id"], "kind": ref["kind"]}
                )
            for row in rows:
                row["trial_evidence"] = [
                    ref
                    for ref in related.get(row["operation"], [])
                    if ref["id"] != row["id"]
                ]
        extra["growth"] = db.execute(
            """SELECT n.id,n.kind,n.created,n.title,n.status,
            CASE WHEN n.kind IN ('evaluation','acceptance') THEN left(n.body,4096) END AS body,
            n.metadata || jsonb_strip_nulls(jsonb_build_object('tokens',u.tokens,'cpu_ns',a.cpu_ns,'wall_ms',a.wall_ms)) AS metadata
            FROM arc_node n LEFT JOIN arc_compute a ON a.operation=n.operation AND
             a.role=CASE WHEN n.kind='evaluation' THEN 'grade' ELSE n.author END
            LEFT JOIN arc_usage u ON u.campaign=n.campaign AND u.operation=n.operation::text||':'||n.author
            WHERE n.campaign=%s AND (n.kind IN ('evaluation','acceptance','report')
              OR (n.kind='decision' AND n.author='mastermind' AND n.evidence IS NOT NULL))
            ORDER BY n.id DESC LIMIT 100""",
            (campaign,),
        ).fetchall()
    synthetic = db.execute(
        "SELECT 1 FROM arc_usage WHERE campaign=%s AND receipt->>'synthetic'='true' LIMIT 1",
        (campaign,),
    ).fetchone()
    return dict(
        **extra,
        nodes=rows,
        edges=edges,
        frontier=frontier[:100],
        frontier_next=int(frontier_offset) + 100 if len(frontier) > 100 else None,
        next=rows[limit - 1]["id"] if more else None,
        summary=summary["body"] if summary else "",
        objective=c["config"].get("objective"),
        usage=dict(
            tokens=c["spent"],
            budget=c["budget"],
            ceiling=c["ceiling"],
            synthetic=bool(synthetic),
            unknown_charges=c["unknowns"],
            **compute,
        ),
    )


def artifact(db, campaign, key):
    row = db.execute(
        """SELECT a.data,a.digest FROM arc_artifact a JOIN arc_node n ON n.evidence=a.digest
        WHERE n.campaign=%s AND n.id=%s""",
        (campaign, int(key)),
    ).fetchone()
    if not row:
        raise ValueError("missing evidence")
    raw = bytes(row["data"])
    if digest(raw) != row["digest"]:
        raise ValueError("evidence digest mismatch")
    return json.loads(raw)


def public_artifact(db, campaign, key):
    """Return only deliberately published evidence classes to the private dashboard."""
    n = lookup(db, campaign, int(key))
    if n["kind"] not in ("evaluation", "implementation", "citation"):
        raise ValueError("private evidence")
    return artifact(db, campaign, key)


def citation(db, w, item, report_id):
    name = item["name"]
    if not isinstance(name, str) or "/" in name or not name:
        raise ValueError("expected a handoff file")
    row = db.execute(
        """SELECT s.attempt,f.digest,a.data FROM arc_workspace s
        JOIN arc_workspace_file f USING(workspace) JOIN arc_artifact a USING(digest)
        JOIN arc_work w USING(operation)
        WHERE w.campaign=%s AND s.operation=%s AND s.role='worker' AND s.state='collected'
        AND f.path=%s""",
        (w["campaign"], w["operation"], "artifacts/" + name),
    ).fetchone()
    if not row or digest(bytes(row["data"])) != row["digest"]:
        raise ValueError("missing handoff artifact")
    ref = dict(
        name=name,
        sha256=row["digest"],
        size=len(row["data"]),
        attempt=str(row["attempt"]),
    )
    key = node(
        db,
        w["campaign"],
        "citation",
        "Handoff reference",
        name,
        author="controller",
        operation=w["operation"],
        metadata=ref,
        evidence=store(db, encode(ref)),
    )
    edge(db, w["campaign"], report_id, key, "derived_from")


def context(db, campaign, focus=None):
    """Bound recent state; include relevant older records even outside this window."""
    page = view(db, campaign, limit=24, dashboard=False)
    if focus:
        near = view(db, campaign, node=focus, limit=16, dashboard=False)
        known = {n["id"] for n in page["nodes"]}
        page["nodes"].extend(n for n in near["nodes"] if n["id"] not in known)
        page["edges"].extend(near["edges"])
    from .chat import retry

    page["nodes"] = [
        n
        for n in page["nodes"]
        if n["kind"] != "summary" and not (n["kind"] == "guidance" and retry(n["body"]))
    ]
    visible = {n["id"] for n in page["nodes"]}
    page["edges"] = [
        e for e in page["edges"] if e["source"] in visible and e["target"] in visible
    ]
    for row in page["nodes"]:
        if len(row["body"]) > 1200 or row["kind"] in ("evaluation", "diagnostic"):
            row["more"] = (
                "research.get_evidence"
                if row["kind"] == "evaluation"
                else "research.get_node"
            )
        row["body"] = (
            "" if row["kind"] in ("evaluation", "diagnostic") else row["body"][:1200]
        )
        row["metadata"] = {
            k: v
            for k, v in row["metadata"].items()
            if k
            in (
                "lineage",
                "stale",
                "base",
                "items",
                "conflicts",
                "verdict",
                "head",
                "file_count",
                "output_error",
                "attention",
                "category",
                "affects",
                "reason",
                "source",
            )
        }
    # The dashboard cursor indexes a different sort order. The agent can
    # retrieve the complete list through investigations.list, newest first.
    page.pop("frontier_next", None)
    page["frontier_count"] = db.execute(
        "SELECT count(*) AS n FROM arc_frontier WHERE campaign=%s", (campaign,)
    ).fetchone()["n"]
    if page["frontier_count"] > 20:
        page["frontier_more"] = dict(tool="investigations.list", arguments={})
    page["frontier"] = [
        {k: v for k, v in f.items() if k not in ("body", "reason")}
        for f in page["frontier"][:20]
    ]
    page["summary"] = page["summary"][:2500]
    batch = db.execute(
        "SELECT through,content FROM arc_digest WHERE campaign=%s ORDER BY through DESC LIMIT 1",
        (campaign,),
    ).fetchone()
    if batch:
        page["consolidated"] = [
            {k: v for k, v in n.items() if k in ("id", "kind", "title", "confidence")}
            for n in batch["content"]["sources"]
            if n["kind"] != "summary"
        ]
    return json.loads(json.dumps(page, default=str))


def check_upstream(snapshot, item):
    choice = item["kind"].split(":")[1]
    reason = item["body"].strip()
    if (
        not reason
        or len(reason) > 2000
        or not snapshot["pending"]
        or item["main"] != snapshot["main"]
    ):
        raise ValueError("invalid upstream decision")
    if choice != "defer" and (
        snapshot["truncated"]
        or snapshot["outside_scope"]
        or snapshot["package_changed"]
        or not snapshot["targets"]
        or (choice == "merge" and snapshot["conflicts"])
        or (
            choice == "delegate"
            and (len(snapshot["conflicts"]) != 1 or len(snapshot["targets"]) != 1)
        )
    ):
        raise ValueError("unsupported upstream scope")
    return choice, reason


def pending(db, op, role):
    return [
        r["pending"]
        for r in db.execute(
            """SELECT m.pending FROM arc_mcp_write m
        JOIN arc_workspace s USING(attempt) WHERE s.operation=%s AND s.role=%s
        AND s.state='collected' AND m.pending IS NOT NULL ORDER BY m.request_id""",
            (op, role),
        ).fetchall()
    ]


def capture(db, w, role, result):
    """Retain the full receipt even for failed research or malformed coordination."""
    op = w["operation"]
    campaign = w["campaign"]
    value = result.get("value") or {}
    if not isinstance(value, dict):
        value = {}
    report = value.get("report")
    author = (
        "analist"
        if role == "worker" and w["spec"].get("methodology") == "analist"
        else role
    )
    key = node(
        db,
        campaign,
        "decision" if role == "mastermind" else "report",
        author + " " + result.get("state", "unknown"),
        report if isinstance(report, str) else "",
        operation=op,
        author=author,
        status=result.get("state", "unknown"),
        evidence=store(db, encode(result)),
    )
    plan = w["spec"].get("plan")
    if plan:
        edge(db, campaign, key, plan["id"], "investigates")
    # Link immediate tool writes, even if the subsequent model turn failed.
    db.execute(
        """INSERT INTO arc_edge(campaign,source,target,relation)
        SELECT campaign,id,%s,'derived_from' FROM arc_node WHERE operation=%s
        AND author=%s AND id<>%s AND kind NOT IN ('report','implementation')
        ON CONFLICT DO NOTHING""",
        (key, op, author, key),
    )
    if result.get("state") != "finished":
        return key
    if role == "worker":
        from .mcp import artifacts

        artifacts.publish(db, op, key)
        if result.get("output_status", {}).get("error"):
            db.execute(
                "UPDATE arc_node SET metadata=metadata || %s WHERE id=%s",
                (Jsonb(dict(output_error=result["output_status"]["error"])), key),
            )
    from . import agenda

    if not agenda.current(db, campaign, w["spec"]):
        return key
    writes = pending(db, op, role)
    for item in sorted(writes, key=lambda record: record.get("kind") == "briefing"):
        # Adaptive actions require the subsequent usage and reservation checks.
        if item.get("kind") in (
            "adaptive",
            "knowledge",
            "yield_for_environment",
            "goals.review",
        ):
            continue
        try:
            with db.transaction():
                if item.get("kind") == "briefing":
                    from . import briefing

                    if not w.get("cancel_reason"):
                        briefing.save(db, w, author, item, key)
                elif role == "worker" and item.get("kind") == "cite_artifact":
                    citation(db, w, item, key)
                elif role == "mastermind" and item.get("kind") in (
                    "upstream:defer",
                    "upstream:merge",
                    "upstream:adapt",
                    "upstream:delegate",
                ):
                    snapshot = w["spec"]["snapshot"]
                    choice, reason = check_upstream(snapshot, item)
                    if db.execute(
                        "SELECT 1 FROM arc_node WHERE operation=%s AND metadata ? 'upstream_action'",
                        (op,),
                    ).fetchone():
                        raise ValueError("multiple upstream decisions")
                    if not db.execute(
                        """UPDATE arc_upstream SET reviewed=observed,action=%s,updated=now()
                        WHERE campaign=%s AND observed=%s AND research=%s RETURNING campaign""",
                        (choice, campaign, item["main"], snapshot["base"]),
                    ).fetchone():
                        raise ValueError("stale upstream decision")
                    decision = node(
                        db,
                        campaign,
                        "decision",
                        "Upstream " + choice,
                        reason,
                        author=role,
                        operation=op,
                        metadata=dict(main=item["main"], upstream_action=choice),
                    )
                    edge(db, campaign, decision, key, "derived_from")
                elif role == "mastermind" and item.get("kind") == "conclude":
                    end = node(
                        db,
                        campaign,
                        "conclusion",
                        "Director recommends stopping",
                        item["body"].strip(),
                        author=role,
                        operation=op,
                    )
                    edge(db, campaign, end, key, "derived_from")
                else:
                    raise ValueError("unexpected pending operation")
        except (KeyError, ValueError, TypeError, AttributeError):
            node(
                db,
                campaign,
                "diagnostic",
                "Invalid coordination proposal",
                "See the pending tool request.",
                author="controller",
                operation=op,
                evidence=store(db, encode(item)),
            )
    after = db.execute(
        "SELECT coalesce(max(through),0) AS n FROM arc_digest WHERE campaign=%s",
        (campaign,),
    ).fetchone()["n"]
    batch = recall.consolidate(db, campaign, after)
    if batch:
        db.execute(
            "INSERT INTO arc_digest VALUES (%s,%s,%s)",
            (campaign, batch["through"], Jsonb(batch)),
        )
    return key


def select(db, campaign, operation, target=None):
    from .scheduling import ENV_READY, GOAL_READY

    row = db.execute(
        f"""SELECT f.id,n.title,n.body,n.metadata,f.reason,f.priority
        FROM arc_frontier f JOIN arc_node n USING(campaign,id)
        WHERE f.campaign=%s AND f.id=coalesce(%s,f.id) AND f.status='queued' AND {GOAL_READY} AND {ENV_READY} AND NOT EXISTS (
            SELECT 1 FROM arc_edge e JOIN arc_frontier d ON d.id=e.target
            WHERE e.source=f.id AND e.relation='depends_on' AND d.status<>'completed')
        ORDER BY f.priority DESC,f.id LIMIT 1 FOR UPDATE OF f""",
        (campaign, target),
    ).fetchone()
    if row:
        db.execute(
            "UPDATE arc_frontier SET revision=revision+1,operation=%s,status='active' WHERE id=%s",
            (operation, row["id"]),
        )
    return row


def wake(db, c):
    """Consume all prior events atomically with the durable operation reservation."""
    name = c["name"]
    latest = db.execute(
        """SELECT coalesce(max(id),0) AS id FROM arc_node WHERE campaign=%s
           AND author<>'mastermind'""",
        (name,),
    ).fetchone()["id"]
    return db.execute(
        """INSERT INTO arc_cursor(campaign,seen,approval) VALUES (%s,%s,%s)
        ON CONFLICT(campaign) DO UPDATE SET seen=excluded.seen,approval=excluded.approval
        WHERE arc_cursor.seen<excluded.seen OR arc_cursor.approval<>excluded.approval
        RETURNING seen""",
        (name, latest, c["approved"]),
    ).fetchone()


def batch_review(db, campaign, key):
    # The campaign lock serialises terminal transitions. A dependency that
    # failed or was withdrawn must not hold the rest of a batch open forever.
    row = db.execute(
        """SELECT metadata#>>'{wake_policy,batch}' AS batch FROM arc_node
        WHERE campaign=%s AND id=%s""",
        (campaign, key),
    ).fetchone()
    if not row or not row["batch"]:
        return
    group = row["batch"]
    if db.execute(
        """WITH RECURSIVE blocked(id) AS (
         SELECT id FROM arc_frontier WHERE campaign=%s AND status IN ('exhausted','failed','paused')
         UNION SELECT e.source FROM arc_edge e JOIN blocked b ON e.target=b.id WHERE e.relation='depends_on')
       SELECT 1 FROM arc_frontier f JOIN arc_node n USING(campaign,id)
       WHERE f.campaign=%s AND n.metadata#>>'{wake_policy,batch}'=%s
       AND (f.status='active' OR f.status='queued' AND NOT EXISTS (SELECT FROM blocked WHERE id=f.id))""",
        (campaign, campaign, group),
    ).fetchone():
        return
    event = node(
        db,
        campaign,
        "batch_complete",
        "Batch review",
        group,
        author="controller",
        metadata={"batch": group},
    )
    edge(db, campaign, event, key, "closed_by")


def complete(db, w, report):
    campaign = w["campaign"]
    op = w["operation"]
    plan = w["spec"].get("plan")
    if not plan or report.get("conflict"):
        return
    db.execute(
        "UPDATE arc_frontier SET revision=revision+1,status='completed' WHERE operation=%s",
        (op,),
    )
    if not report.get("cancelled"):
        batch_review(db, campaign, plan["id"])
    evaluation = report.get("evaluation")
    if evaluation:
        verdict = evaluation["verdict"]
        impl = w["spec"]["implementation"]
        key = node(
            db,
            campaign,
            "evaluation",
            "Independent evaluation: " + verdict,
            json.dumps(evaluation["evidence"], default=str),
            author="evaluator",
            operation=op,
            evidence=store(db, encode(evaluation)),
            status=verdict,
            confidence="verified" if verdict == "passed" else "measured",
            metadata=dict(
                verdict=verdict,
                goal=(w["spec"].get("agenda") or {}).get("focus"),
                approval=w["spec"].get("revision"),
                head=report["head"],
                base=w["spec"]["snapshot"]["base"],
                evaluator=w["spec"]["live"].get("evaluator"),
                agent_image=w["spec"].get("environment", {}).get("userspace")
                or w["spec"]["live"].get("image"),
                package=w["spec"]["live"].get("package"),
                framework=w["spec"].get("framework"),
                resources=w["spec"]["live"].get("resources"),
                stale=bool(report.get("stale")),
            ),
        )
        edge(db, campaign, key, impl, "tests")
        from . import knowledge

        knowledge.observe(db, w, key, [("evaluation", verdict)])
        if not report.get("stale") and report["head"] != w["spec"]["snapshot"]["base"]:
            accepted = node(
                db,
                campaign,
                "acceptance",
                "Accepted research revision",
                report["head"],
                author="controller",
                operation=op,
                status="accepted",
                confidence="publication",
            )
            edge(db, campaign, accepted, key, "derived_from")
