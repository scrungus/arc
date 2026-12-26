"""Deterministic, campaign-locked scheduling. No external calls in admission."""

import os


def supported():
    return 2 if os.getenv("ARC_SUBSCRIPTION_SLOTS") == "2" else 1


def limit(row, policy):
    maximum = supported()
    requested = policy.get("concurrency", row["config"].get("concurrency", "auto"))
    return maximum if requested == "auto" else min(requested, maximum)


def occupied(db, name):
    return db.execute(
        """SELECT lane,state,evaluating,reserved_tokens,operation
        FROM arc_work WHERE campaign=%s AND state NOT IN ('finished','failed')""",
        (name,),
    ).fetchall()


def balance(c):
    return (
        min(c["budget"], c["ceiling"] if c.get("ceiling") is not None else c["budget"])
        - c["spent"]
        - c.get("chat_reserved", 0)
    )


def available(c, work):
    return max(0, balance(c) - sum(w["reserved_tokens"] for w in work))


def fleet(db):
    return db.execute("""SELECT bool_or(state='unknown') AS unresolved,
                  count(*) FILTER (WHERE state IN ('dispatching','submitted')) AS busy
           FROM arc_turn WHERE slot IN ('subscription','subscription:2')
           AND state IN ('dispatching','submitted','unknown')""").fetchone()


def capacity(db, c, p):
    return capacity_status(
        c,
        p,
        occupied(db, c["name"]),
        fleet(db),
        c["name"] in waiting_for_dependencies(db, c["name"]),
    )


def capacity_status(c, p, active, shared, waiting_on_dependencies):
    reserved = sum(x["reserved_tokens"] for x in active)
    busy = sum(
        x["lane"] in ("mastermind", "worker", "analist")
        and not x["evaluating"]
        for x in active
    )
    grades = [x for x in active if x["lane"] == "grade" or x["evaluating"]]
    free = available(c, active)
    waiting = None
    if any(x["state"] == "unknown" for x in active):
        waiting = "Waiting for usage reconciliation"
    elif c.get("desired") != "running":
        waiting = "Campaign " + c.get("desired", "paused")
    elif free <= 0:
        waiting = "Insufficient unreserved tokens"
    elif busy >= limit(c, p):
        waiting = "All campaign inference slots occupied"
    elif any(not x["evaluating"] for x in grades):
        waiting = "Preparing evaluation"
    elif shared["unresolved"]:
        waiting = "Waiting for shared usage reconciliation"
    elif shared["busy"] >= supported():
        waiting = "Waiting for shared inference capacity"
    elif not active and waiting_on_dependencies:
        waiting = "Waiting for dependencies"
    return dict(
        waiting=waiting,
        budget=c["budget"],
        ceiling=c.get("ceiling"),
        spent=c["spent"],
        reserved=reserved + c.get("chat_reserved", 0),
        available=free,
        research_reserved=reserved,
        chat_reserved=c.get("chat_reserved", 0),
        inference=dict(
            configured=c["config"].get("concurrency", "auto"),
            effective=limit(c, p),
            occupied=busy,
        ),
        evaluations=dict(
            running=sum(x["state"] == "submitted" for x in grades),
            queued=sum(x["state"] != "submitted" for x in grades),
        ),
    )


ENV_READY = """(f.environment_requirements='[]' OR EXISTS (
    SELECT FROM arc_environment_current env WHERE env.campaign=f.campaign
    AND env.inventory @> f.environment_requirements))"""

GOAL_READY = """(f.goal IS NULL OR EXISTS (SELECT FROM arc_agenda a
     WHERE a.campaign=f.campaign AND a.focus=f.goal AND a.waiting IS NULL))"""

READY = f"""
        {GOAL_READY} AND {ENV_READY} AND
        (t.purpose IS DISTINCT FROM 'analist' OR NOT EXISTS (
          SELECT FROM arc_work w WHERE w.campaign=f.campaign AND w.lane='analist'
          AND w.state NOT IN ('finished','failed')))
        AND NOT EXISTS (SELECT FROM arc_edge e JOIN arc_frontier d ON d.id=e.target
          WHERE e.source=f.id AND e.relation='depends_on' AND d.status<>'completed')
"""


def waiting_for_dependencies(db, name=None):
    return {
        row["campaign"]
        for row in db.execute(
            """SELECT f.campaign FROM arc_frontier f
        LEFT JOIN arc_method_task t ON t.campaign=f.campaign AND t.investigation=f.id
        WHERE f.status='queued' AND (%s::text IS NULL OR f.campaign=%s)
        GROUP BY f.campaign HAVING NOT bool_or(""" + READY + ")",
            (name, name),
        )
    }


def ready(db, name, lock=True):
    return db.execute(
        """SELECT f.id,coalesce(t.purpose,'worker') AS purpose
        FROM arc_frontier f LEFT JOIN arc_method_task t ON t.campaign=f.campaign AND t.investigation=f.id
        WHERE f.campaign=%s AND f.status='queued' AND
        """
        + READY
        + """
        ORDER BY f.priority DESC,f.id LIMIT 2"""
        + (" FOR UPDATE OF f" if lock else ""),
        (name,),
    ).fetchall()


def parent(db, c, investigation):
    # Only an approved, successfully collected director may seed a sibling.
    return db.execute(
        """SELECT w.operation, w.spec->'snapshot' AS snapshot
        FROM arc_work w JOIN arc_turn t USING(operation)
        JOIN arc_upstream u ON u.campaign=w.campaign
        JOIN arc_node proposed ON proposed.campaign=w.campaign AND proposed.id=%s
        WHERE w.campaign=%s AND t.role='mastermind' AND t.state='finished'
          AND w.spec->>'revision'=%s AND w.spec#>>'{snapshot,base}'=u.research
          AND w.spec#>>'{snapshot,main}'=u.observed
          AND w.state NOT IN ('failed','unknown')
          AND (NOT EXISTS (
            SELECT FROM arc_node d WHERE d.operation=proposed.operation
            AND proposed.author='mastermind' AND d.kind='disposition' AND d.metadata->>'role'='mastermind')
            OR (w.spec->>'intent_epoch'=%s AND EXISTS (
              SELECT FROM arc_node d JOIN arc_edge e ON e.source=d.id
              WHERE d.operation=w.operation AND d.kind='decision' AND d.author='mastermind'
                AND e.target=proposed.id AND e.relation IN ('authorizes','reuses')
                AND NOT EXISTS (SELECT FROM arc_node intervention
                  WHERE intervention.campaign=w.campaign AND intervention.author='operator'
                    AND intervention.id>d.id))))
        ORDER BY (w.operation=proposed.operation) DESC NULLS LAST,w.created DESC LIMIT 1""",
        (investigation, c["name"], str(c["approved"]), str(c["intent_epoch"])),
    ).fetchone()


def signals(db, c, seen, idle):
    # Ordinary tool writes never buy a turn. A group waits for its last
    # member, including evaluation. Idle fallback consumes suppressed reports.
    return db.execute(
        """SELECT n.id,n.author,n.kind FROM arc_node n
       LEFT JOIN arc_work w ON w.operation=n.operation
       WHERE n.campaign=%s AND n.id>%s AND n.author NOT IN ('mastermind','import') AND (
         (n.author='operator' AND NOT n.metadata ? 'challenge')
         OR (n.metadata->>'attention'='requested' AND EXISTS (
            SELECT FROM arc_edge e JOIN arc_frontier f ON f.id=e.target
            WHERE e.source=n.id AND e.relation='affects' AND f.status IN ('active','queued') AND f.cancellation IS NULL))
         OR (n.kind='control' AND n.metadata ? 'challenge' AND EXISTS (
           WITH RECURSIVE relevant(id) AS (
             SELECT id FROM arc_frontier WHERE campaign=n.campaign AND status='active' AND cancellation IS NULL
             UNION SELECT e.target FROM arc_edge e JOIN relevant r ON e.source=r.id WHERE e.relation='depends_on')
           SELECT FROM relevant r JOIN arc_edge e ON e.source=r.id WHERE e.target::text=n.metadata->>'challenge'))
         OR n.kind IN ('diagnostic','constraint','measurement','method_decision','batch_complete') AND n.author IN ('controller','evaluator')
         OR n.kind IN ('report','evaluation') AND NOT n.metadata ? 'yielded' AND n.author IN ('worker','analist','evaluator') AND (
           %s OR (w.spec#>>'{plan,metadata,wake_policy,batch}' IS NULL AND
           coalesce(w.spec#>>'{plan,metadata,wake_policy,on_completion}','true')='true')))
       ORDER BY n.author='operator' DESC,n.id DESC LIMIT 1""",
        (c["name"], seen, idle),
    ).fetchone()


def choose(db, c, p):
    name = c["name"]
    active = occupied(db, name)
    if any(
        x["state"] == "unknown"
        or (x["lane"] == "grade" and not x["evaluating"])
        for x in active
    ):
        return
    if sum(x["lane"] != "grade" for x in active) >= limit(c, p):
        return
    cursor = db.execute(
        "SELECT * FROM arc_cursor WHERE campaign=%s AND approval=%s",
        (name, c["approved"]),
    ).fetchone()
    budget = balance(c) - sum(x["reserved_tokens"] for x in active)
    queue = ready(db, name)
    planning = any(x["lane"] == "mastermind" for x in active)
    notice = (
        signals(db, c, cursor["seen"], not active and not queue) if cursor else None
    )
    agenda = db.execute(
        "SELECT * FROM arc_agenda WHERE campaign=%s", (name,)
    ).fetchone()
    if agenda and agenda["waiting"] and not notice:
        return
    if agenda and not active and not queue and cursor and not notice:
        # A single funded review may repair an idle cursor. Dependency waits
        # and unfinished pre-migration operations never buy polling turns.
        if (
            agenda["review_operation"]
            or db.execute(
                """SELECT 1 FROM arc_frontier WHERE campaign=%s AND status='queued'
               AND (goal IS NULL OR goal=%s) LIMIT 1""",
                (name, agenda["focus"]),
            ).fetchone()
        ):
            return
        return ("mastermind", None, None, budget)
    prefer = bool(
        queue
        and cursor
        and (cursor["prefer_worker"] or budget == 1)
        and (not notice or notice["author"] != "operator")
    )
    if not planning and (not cursor or notice and not prefer):
        return ("mastermind", None, None, budget)
    if not queue or planning:
        return
    origin = parent(db, c, queue[0]["id"])
    if not origin:
        if not active and not (agenda and agenda["review_operation"]):
            return ("mastermind", None, None, budget)
        return
    task = queue[0]
    return (
        "analist" if task["purpose"] == "analist" else "worker",
        task["id"],
        origin,
        budget,
    )


def estimate(db, name, policy, budget, planning):
    """Use recent verified usage to raise a low initial estimate."""
    recent = db.execute(
        """SELECT u.tokens FROM arc_turn t JOIN arc_work w USING(operation)
           JOIN arc_usage u ON u.campaign=w.campaign AND u.operation=t.operation::text||':'||t.role
           WHERE w.campaign=%s AND t.role=%s AND t.state='finished' AND u.tokens>0
           ORDER BY t.updated DESC LIMIT 8""", (name, "mastermind" if planning else "worker")
    ).fetchall()
    if recent:
        mean = sum(r["tokens"] for r in recent) // len(recent)
        policy = dict(policy, reserve=max(policy["reserve"], mean))
    return reserve_amount(policy, budget, planning)


def reserve_amount(p, budget, planning):
    count = 2 if planning and budget >= 2 else 1
    return max(0, min(p["reserve"], budget // count))


def refit(db, campaign, operation):
    """Under the campaign lock, shrink an unissued hold after sibling settlement."""
    rows = occupied(db, campaign["name"])
    left = balance(campaign)
    own = 0
    for row in rows:
        if str(row["operation"]) == str(operation):
            own = row["reserved_tokens"]
        else:
            left -= row["reserved_tokens"]
    amount = max(0, min(left, own))
    if amount != own:
        db.execute("UPDATE arc_work SET reserved_tokens=%s WHERE operation=%s", (amount, operation))
    return amount


AGENT_COLUMNS = """w.operation::text AS agent,w.lane AS role,w.state,
        (w.spec#>>'{plan,id}')::bigint AS investigation,w.spec#>>'{plan,title}' AS task,
        w.spec#>>'{snapshot,base}' AS base,w.spec#>'{plan,metadata,targets}' AS targets,
        w.reserved_tokens,w.cancel_reason IS NOT NULL AS cancelling,
        greatest(0,extract(epoch FROM now()-w.created)::int) AS elapsed_seconds"""


def dashboard_work(db):
    from collections import defaultdict

    by_campaign = defaultdict(list)
    for row in db.execute(
        "SELECT campaign, lane, evaluating, " + AGENT_COLUMNS + """
        FROM arc_work w WHERE w.state NOT IN ('finished','failed') ORDER BY w.created"""
    ):
        by_campaign[row.pop("campaign")].append(row)
    return by_campaign


def agents(db, name):
    return db.execute(
        "SELECT " + AGENT_COLUMNS + """
        FROM arc_work w WHERE campaign=%s AND w.state NOT IN ('finished','failed')
        ORDER BY w.created LIMIT 24""",
        (name,),
    ).fetchall()
