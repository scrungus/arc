"""Campaign goals. Writers hold the campaign lock before the agenda lock."""

from psycopg.types.json import Jsonb

from . import assessment


REVIEW_EVIDENCE = ("evaluation", "report", "finding", "measurement")


def migrate(db):
    db.execute("""
        ALTER TABLE arc_message ADD COLUMN IF NOT EXISTS suggestion jsonb;
        CREATE TABLE IF NOT EXISTS arc_agenda (
            campaign text PRIMARY KEY REFERENCES arc_campaign,
            revision bigint NOT NULL DEFAULT 1,
            focus bigint,
            review_generation bigint NOT NULL DEFAULT 0,
            material_signal bigint NOT NULL DEFAULT -1,
            review_operation uuid REFERENCES arc_work,
            waiting jsonb,
            legacy text CHECK (legacy IN ('mission','conclusion','budget','ambiguous')),
            conclusion bigint,
            FOREIGN KEY(campaign,conclusion) REFERENCES arc_node(campaign,id)
        );
        CREATE TABLE IF NOT EXISTS arc_goal_event (
            campaign text REFERENCES arc_agenda NOT NULL,
            id bigint GENERATED ALWAYS AS IDENTITY,
            agenda_revision bigint NOT NULL,
            goal bigint NOT NULL,
            revision bigint NOT NULL,
            actor text NOT NULL,
            request text,
            details jsonb NOT NULL,
            created timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY(campaign,id),
            UNIQUE(campaign,goal,revision)
        );
        CREATE TABLE IF NOT EXISTS arc_goal (
            campaign text REFERENCES arc_agenda NOT NULL,
            id bigint NOT NULL,
            revision bigint NOT NULL,
            event bigint NOT NULL,
            status text NOT NULL CHECK(status IN ('queued','active','deferred',
                'achieved','disproved','exhausted','withdrawn')),
            priority int NOT NULL,
            title text NOT NULL,
            question text NOT NULL,
            criterion text NOT NULL,
            constraints text NOT NULL,
            method text,
            evidence bigint[] NOT NULL,
            PRIMARY KEY(campaign,id),
            FOREIGN KEY(campaign,event) REFERENCES arc_goal_event(campaign,id)
        );
        CREATE UNIQUE INDEX IF NOT EXISTS arc_one_focus ON arc_goal(campaign)
            WHERE status='active';
        ALTER TABLE arc_frontier ADD COLUMN IF NOT EXISTS goal bigint;
        ALTER TABLE arc_frontier DROP CONSTRAINT IF EXISTS arc_owner_goal;
        ALTER TABLE arc_frontier ADD CONSTRAINT arc_owner_goal
            FOREIGN KEY (campaign,goal) REFERENCES arc_goal(campaign,id);
    """)
    for row in db.execute(
        "SELECT name FROM arc_campaign WHERE mode='subscription' ORDER BY name"
    ):
        seed(db, row["name"], imported=True)


def record(db, campaign, version, item, actor, request=None):
    event = db.execute(
        """INSERT INTO arc_goal_event(campaign,agenda_revision,goal,revision,actor,request,details)
           VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        (campaign, version, item["id"], item["revision"], actor, request, Jsonb(item)),
    ).fetchone()["id"]
    db.execute(
        """INSERT INTO arc_goal(campaign,id,revision,event,status,priority,title,
                 question,criterion,constraints,method,evidence)
           VALUES (%(campaign)s,%(id)s,%(revision)s,%(event)s,%(status)s,%(priority)s,
                   %(title)s,%(question)s,%(criterion)s,%(constraints)s,%(method)s,%(evidence)s)
           ON CONFLICT (campaign,id) DO UPDATE SET revision=excluded.revision,
               event=excluded.event,status=excluded.status,priority=excluded.priority,
               title=excluded.title,question=excluded.question,criterion=excluded.criterion,
               constraints=excluded.constraints,method=excluded.method,evidence=excluded.evidence""",
        dict(item, campaign=campaign, event=event),
    )


def seed(db, name, imported=False):
    row = db.execute(
        """SELECT c.config->>'objective' AS mission,c.activity,c.spent,c.budget,c.ceiling,
                  u.concluded,
                  (SELECT max(id) FROM arc_node WHERE campaign=c.name
                     AND kind='conclusion' AND author='mastermind') AS conclusion,
                  EXISTS(SELECT FROM arc_incident WHERE campaign=c.name AND cause='budget'
                     AND resolved IS NULL) AS budget_incident
           FROM arc_campaign c LEFT JOIN arc_cursor u ON c.name=u.campaign
           WHERE c.name=%s AND c.mode='subscription'
             AND NOT EXISTS(SELECT FROM arc_agenda WHERE campaign=c.name)
           FOR UPDATE OF c""",
        (name,),
    ).fetchone()
    if not row or not (row["mission"] or "").strip():
        return
    legacy = None
    if imported:
        legacy = "mission"
        limit = min(
            row["budget"],
            row["ceiling"] if row["ceiling"] is not None else row["budget"],
        )
        if row["concluded"]:
            legacy = "conclusion" if row["conclusion"] else "ambiguous"
        elif row["activity"] == "completed":
            legacy = (
                "budget"
                if row["budget_incident"] or row["spent"] >= limit
                else "ambiguous"
            )
    if not db.execute(
        """INSERT INTO arc_agenda(campaign,focus,legacy,conclusion) VALUES (%s,1,%s,%s)
           ON CONFLICT DO NOTHING RETURNING campaign""",
        (name, legacy, row["conclusion"]),
    ).fetchone():
        return
    record(
        db,
        name,
        1,
        dict(
            id=1,
            revision=1,
            title=row["mission"],
            question=row["mission"],
            status="active",
            priority=0,
            criterion="",
            constraints="",
            method=None,
            evidence=[],
        ),
        "migration" if imported else "operator",
    )
    db.execute(
        "UPDATE arc_frontier SET goal=1 WHERE campaign=%s AND goal IS NULL", (name,)
    )


def dashboard(db, name=None):
    rows = db.execute(
        """SELECT a.campaign,a.revision,a.focus,a.legacy,a.conclusion,a.waiting,
             (SELECT jsonb_agg(g) FROM (
               SELECT id,title,status,question,criterion,priority,revision,method,
                      constraints,evidence,event FROM arc_goal WHERE campaign=a.campaign
               ORDER BY (id=a.focus) DESC,(status='queued') DESC,priority DESC,id LIMIT 32) g) AS goals,
             (SELECT jsonb_agg(h) FROM (
               SELECT id,goal,revision,actor,details->'evidence' AS evidence,
                      details->>'reason' AS reason,details->>'decision' AS decision,details->>'status' AS status,
                      details->>'title' AS title,created FROM arc_goal_event
               WHERE campaign=a.campaign ORDER BY id DESC LIMIT 16) h) AS history
           FROM arc_agenda a WHERE %s::text IS NULL OR a.campaign=%s""",
        (name, name),
    )
    return {row.pop("campaign"): row for row in rows}


def read(db, name):
    return dashboard(db, name).get(name)


def locked(db, name, revision):
    a = db.execute(
        "SELECT * FROM arc_agenda WHERE campaign=%s FOR UPDATE", (name,)
    ).fetchone()
    if not a or type(revision) is not int or a["revision"] != revision:
        raise ValueError("Agenda changed. Review the latest goals.")
    goals = db.execute(
        "SELECT * FROM arc_goal WHERE campaign=%s ORDER BY id FOR UPDATE", (name,)
    ).fetchall()
    return a, {g["id"]: g for g in goals}


def edit(db, name, revision, goal, actor, request, **changes):
    item = {k: v for k, v in goal.items() if k not in ("campaign", "event")}
    item.update(changes, revision=item["revision"] + 1)
    record(db, name, revision, item, actor, request)


def create(db, name, version, key, item, actor, request, *, rank=0):
    record(
        db,
        name,
        version,
        dict(
            id=key,
            revision=1,
            title=item["question"][:300],
            question=item["question"],
            status="queued" if rank else "active",
            priority=-rank,
            criterion=item["criterion"],
            constraints="",
            method=item.get("next_method"),
            evidence=[],
            reason=item["reason"],
            **{k: item[k] for k in ("decision", "novelty", "cost") if k in item},
        ),
        actor,
        request,
    )


def commit(db, name, version, focus, waiting=None):
    db.execute(
        """UPDATE arc_agenda SET revision=%s,focus=%s,waiting=%s,
              review_generation=review_generation+1,review_operation=NULL
              WHERE campaign=%s""",
        (version, focus, Jsonb(waiting) if waiting else None, name),
    )


def review(db, name, op, item):
    """Settle a single validated director decision inside the receipt transaction."""
    from . import graph

    a, goals = locked(db, name, item["revision"])
    if db.execute(
        """SELECT 1 FROM arc_node n JOIN arc_work w ON w.operation=%s
        WHERE n.campaign=%s AND n.author='operator' AND n.created>w.created""",
        (op, name),
    ).fetchone():
        raise ValueError("new direction received")
    focus = a["focus"]
    outcome = item["outcome"]
    version = a["revision"] + 1
    disposition = item["disposition"]
    if item.get("next_method"):
        if disposition != "continue" or (focus and outcome == "retain"):
            raise ValueError("Choose a successor before selecting its evaluator")
        policy = db.execute(
            "SELECT spec FROM arc_work WHERE campaign=%s AND operation=%s", (name, op)
        ).fetchone()["spec"]["live"]
        selected = assessment.select(db, name, policy, item["next_method"])
        item = dict(item, next_method=selected)
    backlog = item.get("backlog", [])
    if backlog and disposition != "continue":
        raise ValueError("backlog requires a continuing review")

    def question_key(text):
        return tuple(assessment.terms(text))

    seen = {question_key(g["question"]) for g in goals.values()}
    for proposal in backlog:
        key = question_key(proposal["question"])
        if not key or key in seen:
            raise ValueError("duplicate or empty question")
        seen.add(key)
    evidence = list(dict.fromkeys(item.get("evidence", [])))
    nodes = []
    for key in evidence:
        node = graph.lookup(db, name, key)
        nodes.append(node)
        if node["operation"]:
            source = db.execute(
                "SELECT spec FROM arc_work WHERE campaign=%s AND operation=%s",
                (name, node["operation"]),
            ).fetchone()
            if (
                not focus
                or not source
                or binding(source["spec"]) != [focus, goals[focus]["revision"]]
            ):
                raise ValueError("evidence belongs to another goal or revision")
        if (
            outcome == "achieved"
            and node["kind"] == "evaluation"
            and node["status"] != "passed"
        ):
            raise ValueError("failed or incomparable grade")
        if node["kind"] not in REVIEW_EVIDENCE:
            raise ValueError("cite campaign evidence")
    method = assessment.verify(db, name, op, item, nodes)
    if focus and goals[focus]["method"] and outcome in ("achieved", "disproved"):
        if method != goals[focus]["method"]:
            raise ValueError("Cite the evaluator selected for this goal")
    if item.get("missing_evaluator") and (
        disposition != "needs_direction" or outcome != "retain"
    ):
        raise ValueError("Keep the goal open while awaiting an evaluator")
    if outcome in ("achieved", "disproved") and not evidence:
        raise ValueError("cite evidence for a resolved goal")
    if outcome in ("deferred", "exhausted") and not item.get("revisit"):
        raise ValueError("provide a condition for revisiting this goal")
    if (
        outcome == "achieved"
        and db.execute(
            """SELECT 1 FROM arc_node n JOIN arc_work w USING(operation)
               WHERE n.campaign=%s AND n.kind='evaluation'
               AND w.spec->'agenda'->>'focus'=%s AND n.status='failed'
               AND NOT EXISTS(SELECT 1 FROM arc_node passed JOIN arc_work later USING(operation)
                WHERE passed.campaign=n.campaign AND passed.kind='evaluation' AND passed.status='passed'
                AND later.spec->'agenda'->>'focus'=w.spec->'agenda'->>'focus' AND passed.id>n.id)
               LIMIT 1""",
            (name, str(focus)),
        ).fetchone()
    ):
        raise ValueError("unresolved failing grade")
    if not focus and outcome != "retain":
        raise ValueError("no current goal")
    outstanding = db.execute(
        """SELECT 1 FROM arc_work WHERE campaign=%s AND operation<>%s
        AND state IN ('reserved','dispatching','submitted','unknown') LIMIT 1""",
        (name, op),
    ).fetchone()
    queue = db.execute(
        """SELECT 1 FROM arc_frontier WHERE campaign=%s
        AND status IN ('queued','active') AND cancellation IS NULL
        AND (goal IS NULL OR goal=%s) LIMIT 1""",
        (name, focus),
    ).fetchone()
    if outcome != "retain" and (outstanding or queue):
        raise ValueError("settle outstanding work first")
    if outcome != "retain":
        edit(
            db,
            name,
            version,
            goals[focus],
            "mastermind",
            str(op),
            method=method,
            criterion=item.get("assessment", {}).get(
                "criterion", goals[focus]["criterion"]
            ),
            status=outcome,
            evidence=evidence,
            reason=item["reason"],
            revisit=item.get("revisit"),
        )
        focus = None
    waiting = None
    if disposition == "needs_direction":
        if (
            outstanding
            or queue
            or not item.get("question")
            or not item.get("options")
            or any(g["status"] == "queued" for g in goals.values())
        ):
            raise ValueError(
                "explain the remaining alternatives after pending work settles"
            )
        options = item["options"]
        if isinstance(options, list):
            options = " · ".join(options)
        waiting = dict(
            question=item["question"],
            options=options,
            reason=item["reason"],
            **(
                {"missing_evaluator": item["missing_evaluator"]}
                if item.get("missing_evaluator")
                else {}
            ),
        )
    elif disposition == "await_result":
        if not outstanding or outcome != "retain":
            raise ValueError("missing outstanding result")
    elif disposition == "continue":
        if focus is None:
            if item.get("next_goal"):
                focus = item["next_goal"]
                if focus not in goals or goals[focus]["status"] != "queued":
                    raise ValueError("choose a queued goal")
                edit(
                    db,
                    name,
                    version,
                    goals[focus],
                    "mastermind",
                    str(op),
                    method=item.get("next_method"),
                    status="active",
                )
            else:
                if not all(
                    item.get(k)
                    for k in ("question", "criterion", "decision", "novelty", "cost")
                ):
                    raise ValueError("describe the successor and decision")
                candidate = question_key(item["question"])
                if not candidate or candidate in seen:
                    raise ValueError("duplicate question")
                focus = max(goals) + 1
                create(db, name, version, focus, item, "mastermind", str(op))
        elif not queue:
            raise ValueError("queue a concrete investigation")
    else:
        raise ValueError("unknown disposition")
    last = max(max(goals), focus or 0)
    for rank, proposal in enumerate(backlog, 1):
        create(
            db,
            name,
            version,
            last + rank,
            dict(proposal, reason=item["reason"]),
            "mastermind",
            str(op),
            rank=rank,
        )
    commit(db, name, version, focus, waiting)
    key = graph.node(
        db,
        name,
        "goal_review",
        "Goal review",
        item["reason"],
        author="mastermind",
        operation=op,
        metadata=dict(
            goal=a["focus"],
            focus=focus,
            revision=version,
            disposition=disposition,
            assessment=item.get("assessment"),
        ),
    )
    for ref in evidence:
        graph.edge(db, name, key, ref, "cites")
    return key


def pin(db, name):
    current = read(db, name)
    if not current:
        return None
    return {k: current[k] for k in ("revision", "focus", "goals")}


def current(db, name, spec):
    snap = spec.get("agenda")
    if not snap:
        return True
    if not spec.get("plan"):
        return bool(
            db.execute(
                "SELECT 1 FROM arc_agenda WHERE campaign=%s AND revision=%s",
                (name, snap["revision"]),
            ).fetchone()
        )
    goal = next((g for g in snap["goals"] if g["id"] == snap["focus"]), None)
    return bool(
        goal
        and db.execute(
            """SELECT 1 FROM arc_goal WHERE campaign=%s AND id=%s
                AND revision=%s AND status='active'""",
            (name, goal["id"], goal["revision"]),
        ).fetchone()
    )


def apply(db, name, data, request):
    """Apply an operator's reviewed change without changing execution authority."""
    from . import graph

    a, goals = locked(db, name, data["agenda_revision"])
    version = a["revision"] + 1
    action = data["change"]
    text = data["body"].strip()
    if not 0 < len(text) <= 2000 or action not in (
        "add",
        "focus",
        "withdraw",
        "defer",
        "reopen",
    ):
        raise ValueError("Invalid goal edit")
    target = data.get("goal")
    if target is not None and (type(target) is not int or target not in goals):
        raise ValueError("Goal unavailable")
    if action in ("withdraw", "defer", "reopen") and not target:
        raise ValueError("Select a goal")
    focus = a["focus"]
    if target and action == "reopen" and goals[target]["status"] == "active":
        raise ValueError("Goal is already active")
    if (
        target
        and action != "reopen"
        and goals[target]["status"] not in ("active", "queued", "deferred")
    ):
        raise ValueError("Reopen this goal first")
    if action in ("withdraw", "defer"):
        edit(
            db,
            name,
            version,
            goals[target],
            "operator",
            request,
            status="withdrawn" if action == "withdraw" else "deferred",
            reason=text,
        )
        if focus == target:
            focus = None
    else:
        if action == "add" and target:
            raise ValueError("New goals cannot replace existing goals")
        activate = action != "add" or focus is None
        if activate and focus and focus != target:
            edit(
                db,
                name,
                version,
                goals[focus],
                "operator",
                request,
                status="deferred",
                reason=text,
            )
        if target:
            edit(
                db,
                name,
                version,
                goals[target],
                "operator",
                request,
                status="active",
                method=None,
                reason=text,
            )
        else:
            target = max(goals) + 1
            record(
                db,
                name,
                version,
                dict(
                    id=target,
                    revision=1,
                    title=text[:300],
                    question=text,
                    criterion="",
                    constraints="",
                    method=None,
                    evidence=[],
                    priority=0,
                    status="active" if activate else "queued",
                ),
                "operator",
                request,
            )
        if activate:
            focus = target
    commit(db, name, version, focus)
    key = graph.node(
        db,
        name,
        "goal_change",
        "Goal " + action,
        text,
        author="operator",
        confidence="guidance",
        metadata=dict(goal=target, focus=focus, revision=version),
    )
    return dict(id=key, revision=version, goal=target)


def binding(spec):
    """A goal revision scopes comparisons independently of unrelated backlog edits."""
    snap = spec.get("agenda")
    if snap:
        return next(
            (
                [g["id"], g["revision"]]
                for g in snap["goals"]
                if g["id"] == snap["focus"]
            ),
            None,
        )


def mission_change(db, name, previous, mission, request):
    """A reviewed mission change cannot silently carry queued work to another scope."""
    a = db.execute(
        "SELECT revision FROM arc_agenda WHERE campaign=%s", (name,)
    ).fetchone()
    if not a or previous == mission:
        return
    state, goals = locked(db, name, a["revision"])
    version = state["revision"] + 1
    for g in goals.values():
        if g["status"] in ("queued", "active"):
            edit(
                db,
                name,
                version,
                g,
                "operator",
                request,
                status="deferred",
                reason="Mission changed",
            )
    target = max(goals) + 1
    create(
        db,
        name,
        version,
        target,
        dict(question=mission, criterion="", reason="Mission changed"),
        "operator",
        request,
    )
    commit(db, name, version, target)
    db.execute("UPDATE arc_agenda SET legacy=NULL WHERE campaign=%s", (name,))
