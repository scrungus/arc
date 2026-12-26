"""Controller-only handlers. All identity and scope come from locked database rows."""

from psycopg.types.json import Jsonb
from .. import agenda, environments, graph, recall, scheduling
from ..storage import encode, digest
from ..workspace import require
from . import artifacts, registry, coordination


def research(db, t, name, a):
    c = t["campaign"]
    if name == "research.compare_results":
        rows = [graph.lookup(db, c, a[k]) for k in ("left", "right")]
        require(
            all(r["kind"] == "evaluation" and r["author"] == "evaluator" for r in rows)
        )
        fields = (
            "base",
            "goal",
            "approval",
            "evaluator",
            "package",
            "framework",
            "resources",
            "agent_image",
        )
        mismatch = [
            k
            for k in fields
            if rows[0]["metadata"].get(k) != rows[1]["metadata"].get(k)
        ]
        missing = [k for k in fields if any(r["metadata"].get(k) is None for r in rows)]
        return dict(
            results=[
                dict(id=r["id"], verdict=r["status"], stale=r["metadata"].get("stale"))
                for r in rows
            ],
            mismatched=mismatch,
            missing=missing,
            warning="Verdicts only. Workload and metric equivalence unverified.",
        )
    if name == "research.get_implementation":
        r = graph.lookup(db, c, a["node"])
        require(r["kind"] == "implementation" and r["author"] == "worker")
        changes = graph.artifact(db, c, r["id"])["changes"]
        allowed = t["spec"]["live"]["paths"]
        paths = sorted(
            k
            for k in changes
            if "**" in allowed
            or any(k == p or (p.endswith("/") and k.startswith(p)) for p in allowed)
        )
        if "path" not in a:
            start = a.get("offset", 0)
            return dict(
                paths=paths[start : start + 16],
                next_offset=start + 16 if start + 16 < len(paths) else None,
            )
        require(a["path"] in paths)
        text = changes[a["path"]]
        return dict(deleted=True) if text is None else artifacts.excerpt(text, a)
    query = dict(kind="recall", **a)
    if name == "research.get_evidence":
        query.update(artifact=True, offset=0)
    if name == "research.get_node":
        query.setdefault("offset", 0)
    if name == "research.get_related":
        query.setdefault("before", 2**63 - 1)
    result = recall.expand(db, c, [query], 24000)[0]
    if name == "research.get_evidence" and "node" in result:
        record = graph.lookup(db, c, a["node"])
        if record["kind"] == "report":
            result["file_count"] = record["metadata"].get("file_count", 0)
        if record["kind"] == "evaluation":
            result["provenance"] = {
                k: record["metadata"].get(k)
                for k in ("base", "package", "framework", "stale", "agent_image")
            }
    return result


def invoke(db, t, name, args):
    write = registry.check(registry.profile(t["role"], t.get("spec", {})), name, args)
    if name == "tools.batch":
        role = registry.profile(t["role"], t["spec"])
        results = []
        for index, call in enumerate(args["reads"]):
            try:
                tool, fields = registry.unpack(role, call)
                require(
                    tool.startswith(("research.", "knowledge.", "observations."))
                    and not registry.TOOLS[tool][1]
                )
                value = invoke(db, t, tool, fields)
                if "error" in value:
                    entry = dict(status="failed", retry=index)
                elif len(encode(value)) > 3500:
                    entry = dict(status="omitted", retry=index)
                else:
                    entry = dict(status="ok", value=value)
            except (ValueError, KeyError, TypeError, RecursionError):
                entry = dict(status="failed", retry=index)
            results.append(entry)
        return dict(results=results)
    if name == "tools.search":
        return environments.discover(
            db, t["campaign"], registry.profile(t["role"], t["spec"]), args
        )
    if name in registry.REPO_READS:
        from ..repository_tools import research_read
        return research_read(t,name,args)
    c = t["campaign"]
    if not write and name.startswith("environment."):
        return environments.read(db, c, name, args)
    if name == "artifacts.list":
        return artifacts.page(db, c, args)
    if name == "artifacts.read":
        return artifacts.read(db, c, args)
    if name == "investigations.list":
        return coordination.frontier(db, c, args)
    if name == "investigations.check_overlap":
        return coordination.overlap(db, c, args)
    if name in ("agents.list", "campaign.capacity"):
        row = db.execute("SELECT * FROM arc_campaign WHERE name=%s", (c,)).fetchone()
        result = scheduling.capacity(db, row, t["spec"]["live"])
        if name == "agents.list":
            return dict(agents=scheduling.agents(db, c), inference=result["inference"])
        return result
    if name == "evaluators.inspect":
        from .. import evolution

        return evolution.inspect(db, c, args)
    if not write and name.startswith(("knowledge.", "observations.")):
        from .. import knowledge

        return knowledge.read(
            db, c, name, args, t["spec"]["live"], t["spec"]["snapshot"]["base"]
        )
    if not write:
        return research(db, t, name, args)
    a = args.copy()
    request = a.pop("request_id")
    fingerprint = digest(encode([name, a]))
    key = t["attempt"], request
    old = db.execute(
        "SELECT fingerprint,outcome FROM arc_mcp_write WHERE attempt=%s AND request_id=%s",
        key,
    ).fetchone()
    if old:
        if old["fingerprint"] != fingerprint:
            return {"error": "request_id conflict"}
        return old["outcome"]
    if t.get("cancel_reason"):
        return {"error": "investigation cancelled"}
    # Allow idempotent replays but never stage another effect after yielding.
    if (
        t["role"] == "worker"
        and db.execute(
            """SELECT 1 FROM arc_mcp_write WHERE attempt=%s AND pending IS NOT NULL
                      AND (%s OR pending->>'kind'='yield_for_environment')""",
            (t["attempt"], name == "environment.yield_for_environment"),
        ).fetchone()
    ):
        raise ValueError("yield must be the only pending outcome")
    if not agenda.current(db, c, t.get("spec", {})):
        raise ValueError("goal changed")
    # Reject invalid citations before consuming the one pending review. The
    # receipt transaction still checks evidence, goal revision and outcome.
    if name == "goals.review" and any(
        graph.lookup(db, c, node)["kind"] not in agenda.REVIEW_EVIDENCE
        for node in set(a.get("evidence", []))
    ):
        return {"error": "Cite only evaluation, report, finding or measurement IDs as evidence."}
    outcome, pending = mutate(db, t, name, a)
    db.execute(
        "INSERT INTO arc_mcp_write VALUES (%s,%s,%s,%s,%s)",
        (*key, fingerprint, Jsonb(outcome), Jsonb(pending) if pending else None),
    )
    return outcome


def mutate(db, t, name, a):
    c, op, role = t["campaign"], t["operation"], t["role"]
    if name == "environment.yield_for_environment":
        from .. import environment_wait

        return environment_wait.stage(db, t, a)
    if name in ("environment.request", "environment.retry"):
        return environments.write(db, t, name, a), None
    if name == "campaign.update_briefing":
        from .. import briefing

        author = registry.profile(role, t["spec"])
        briefing.validate(db, c, author, a)
        require(
            not db.execute(
                "SELECT 1 FROM arc_mcp_write WHERE attempt=%s AND pending->>'kind'='briefing'",
                (t["attempt"],),
            ).fetchone()
        )
        return dict(status="pending successful receipt"), dict(a, kind="briefing")
    if name.startswith("knowledge."):
        from .. import knowledge

        return knowledge.stage(db, t, name, a)
    if name.startswith(
        ("measurements.", "evaluations.", "evaluators.", "methodology.")
    ):
        from .. import evolution

        return evolution.stage(db, t, name, a)
    if name == "investigations.cancel":
        return coordination.cancel(db, t, a)
    if name in ("investigations.reprioritise", "investigations.exhaust"):
        row = db.execute(
            """UPDATE arc_frontier SET revision=revision+1,status=%s,
            priority=coalesce(%s,priority),reason=coalesce(%s,reason)
            WHERE campaign=%s AND id=%s AND revision=%s AND status='queued' RETURNING revision""",
            (
                "exhausted" if name.endswith("exhaust") else "queued",
                a.get("priority"),
                a.get("body"),
                c,
                a["id"],
                a["expected_revision"],
            ),
        ).fetchone()
        if not row:
            return {"error": "queue conflict, refresh investigations.list"}, None
        if name.endswith("exhaust"):
            graph.batch_review(db, c, a["id"])
        decision = graph.node(
            db,
            c,
            "decision",
            name,
            a.get("body", str(a.get("priority"))),
            author=role,
            operation=op,
        )
        graph.edge(
            db,
            c,
            decision,
            a["id"],
            "exhausts" if name.endswith("exhaust") else "reprioritises",
        )
        return dict(id=a["id"], revision=row["revision"], status="committed"), None
    if name in ("goals.review", "artifacts.cite_input", "upstream.recommend"):
        if name == "artifacts.cite_input":
            require(
                "/" not in a["name"]
                and db.execute(
                    """SELECT 1 FROM arc_workspace_file f JOIN arc_workspace s USING(workspace)
                WHERE s.attempt=%s AND f.path=%s""",
                    (t["attempt"], "artifacts/" + a["name"]),
                ).fetchone()
            )
            a["kind"] = "cite_artifact"
        elif name == "goals.review":
            require(a["revision"] == t["spec"]["agenda"]["revision"])
            require(
                not db.execute(
                    "SELECT 1 FROM arc_mcp_write WHERE attempt=%s AND pending->>'kind'='goals.review'",
                    (t["attempt"],),
                ).fetchone()
            )
            a["kind"] = name
        else:
            a["kind"] = "upstream:" + a.pop("choice")
            graph.check_upstream(t["spec"]["snapshot"], a)
            require(
                not db.execute(
                    "SELECT 1 FROM arc_mcp_write WHERE attempt=%s AND pending->>'kind' LIKE 'upstream:%%'",
                    (t["attempt"],),
                ).fetchone()
            )
        return dict(status="pending successful receipt"), a
    kind = name.removeprefix("research.record_")
    if name == "investigations.create":
        kind = "investigation" if role == "mastermind" else "follow_up"
        if a.get("artifact_ids"):
            artifacts.attach(db, c, a["artifact_ids"], {})
        if kind == "follow_up":
            a.setdefault("links", []).append(
                dict(target=t["investigation"], relation="follows_up")
            )
    author = registry.profile(role, t.get("spec", {}))
    if kind == "finding" and "escalation" in a:
        return coordination.escalate(db, t, a, author)
    if kind == "investigation":
        from .. import assessment

        experiment = assessment.experiment(db, t, a)
        hypotheses = [
            link["target"]
            for link in a.get("links", [])
            if graph.lookup(db, c, link["target"])["kind"] == "hypothesis"
        ]
        hints = coordination.overlap(db, c, dict(a, hypothesis_ids=hypotheses))[
            "matches"
        ]
    node = graph.add(
        db,
        c,
        dict(a, kind=kind),
        author,
        op,
        experiment=experiment if kind == "investigation" else None,
    )
    if kind == "investigation":
        if experiment:
            previous = db.execute(
                """SELECT f.status FROM arc_frontier f JOIN arc_node n USING(campaign,id)
                   WHERE f.campaign=%s AND f.id=%s AND n.operation IS DISTINCT FROM %s""",
                (c, node, op),
            ).fetchone()
            if previous:
                return (
                    dict(
                        id=node, status="existing " + previous["status"], overlaps=hints
                    ),
                    None,
                )
        if a.get("environment_requirements"):
            build = environments.submit(
                db,
                c,
                environments.active(db, c)["epoch"],
                a["environment_requirements"],
                author,
                a["title"],
                t["spec"]["live"]["image"],
            )
            db.execute(
                "UPDATE arc_frontier SET environment_build=%s WHERE campaign=%s AND id=%s",
                (build, c, node),
            )
        return dict(id=node, status="committed", overlaps=hints), None
    return (
        dict(id=node, status="proposed" if kind == "follow_up" else "committed"),
        None,
    )
