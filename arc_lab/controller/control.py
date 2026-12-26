"""Optimistic operator controls and durable scheduling. All calls use a dedicated connection."""

import os
import re
import uuid

from psycopg.types.json import Jsonb

from .storage import approval_digest
from . import (
    agenda,
    assessment,
    checks,
    environments,
    execution,
    graph,
    incidents,
    live,
    resources,
    scheduling,
)
from .storage import audit, digest, encode, store, lock_owner

LEADER = 12401655
VISIBLE = """evaluator_grant,discovery_status,run_intent,intent_epoch,name,repository,package,github_project,mode,desired,activity,config,blockers,revision,
             approved,budget,ceiling,spent,chat_reserved,unknowns,waived_unknowns,source_digest,updated,last_turn,report->'counts' AS history_counts"""
MAX = 2**53 - 1


def setup_issue(db, row):
    if row.get("discovery_status") == "pending":
        return "Repository discovery is in progress."


def by_campaign(db, sql):
    result = {}
    for row in db.execute(sql):
        result[row.pop("campaign")] = row
    return result


def campaigns(db):
    rows = db.execute(f"SELECT {VISIBLE} FROM arc_campaign ORDER BY name").fetchall()
    demos = {
        r["campaign"]
        for r in db.execute("""SELECT DISTINCT campaign FROM arc_usage
            WHERE receipt->>'synthetic'='true'""")
    }
    shared = scheduling.fleet(db)
    waiting = scheduling.waiting_for_dependencies(db)
    agendas = agenda.dashboard(db)
    toolkits = environments.dashboard(db)
    work = scheduling.dashboard_work(db)
    proposals = by_campaign(
        db,
        """SELECT DISTINCT ON (campaign) campaign,action,
        changes->>'research' AS research,changes->>'url' AS url,created FROM arc_audit
        WHERE source='cli' AND action IN ('draft-intent','draft-opened')
        ORDER BY campaign,id DESC""",
    )
    benchmarks = by_campaign(
        db,
        """SELECT DISTINCT ON (w.campaign) w.campaign,
        w.state,w.evidence,w.updated,w.spec->'promotion'->>'main' AS main,
        w.spec->'promotion'->>'research' AS research,r.result->'qualified' AS qualified
        FROM arc_work w JOIN arc_review r USING(operation)
        WHERE w.spec ? 'promotion' ORDER BY w.campaign,w.created DESC""",
    )
    upstream = {r["campaign"]: r for r in db.execute("SELECT * FROM arc_upstream")}
    discoveries = by_campaign(
        db,
        """SELECT campaign,receipt->'scope' AS scope,
        jsonb_array_length(receipt->'claims') AS leads,review_revision IS NOT NULL AS commissioned FROM arc_knowledge_import
        WHERE source='repository'""",
    )
    for row in rows:
        name = row["name"]
        row["synthetic"] = row["name"] in demos
        if row["mode"] == "subscription":
            row["agenda"] = agendas.get(name)
            policy, checks = live.admission(row)
            row["capacity_status"] = scheduling.capacity_status(
                row, policy or {}, work[name], shared, name in waiting
            )
            if name in toolkits:
                row["toolkit"] = toolkits[name]
                if (
                    toolkits[name]["waiting"]
                    and row["capacity_status"]["waiting"] == "Waiting for dependencies"
                ):
                    row["capacity_status"]["waiting"] = "Waiting for environment"
            row["agents"] = [
                {k: v for k, v in item.items() if k not in ("lane", "evaluating")}
                for item in work[name][:24]
            ]
            row["checks_editable"] = execution.grant_for(row) is None
            try:
                row["execution_policy"] = execution.summary(row, policy)
            except (KeyError, TypeError, ValueError):
                pass  # Admission reports invalid bindings without hiding other campaigns.
            if row["desired"] == "paused" and work[name]:
                checks["issues"].append(
                    "An outstanding operation must finish or be reconciled."
                )
                checks["eligible"] = False
            if issue := setup_issue(db, row):
                checks["issues"].append(issue)
                checks["eligible"] = False
            row["eligible"] = checks.pop("eligible")
            row["admission"] = checks
            if row.get("discovery_status") == "complete":
                row["discovery"] = discoveries.get(name)
            row["proposal"] = proposals.get(name)
            row["benchmark"] = benchmarks.get(name)
            row["upstream"] = upstream.get(name)
            if policy and "resource_ceiling" in policy:
                row["capacity"] = dict(
                    ceiling=policy["resource_ceiling"], effective=policy["resources"]
                )
            row["github_app"] = live.app_transport()
            row["key_registered"] = live.registration(row["name"], row["repository"])
        row.pop("evaluator_grant", None)
    from . import briefing

    briefing.attach(db, rows)
    incidents.attach(db, rows)
    return rows


def config(data, prior=None):
    objective, model = data.get("objective"), data.get("model")
    if not isinstance(objective, str) or not objective.strip() or len(objective) > 2000:
        raise ValueError("provide a bounded objective")
    if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", model):
        raise ValueError("invalid model")
    result = dict(objective=objective, model=model)
    prior = prior or {}
    if "agent_models" in data and "effort" in data:
        raise ValueError("Choose shared or per-agent settings.")
    if "agent_models" in data:
        result["agent_models"] = data["agent_models"]
    elif "effort" in data:
        result["effort"] = data["effort"]
    elif prior.get("model") == model:
        for key in ("agent_models", "effort"):
            if key in prior:
                result[key] = prior[key]
    if "agent_models" in result or "effort" in result:
        agents = execution.profiles(result)
        execution.validate_profiles(agents)
        if model != agents["mastermind"]["model"]:
            raise ValueError("Inconsistent Mastermind model")
    limit = data.get("concurrency", "auto")
    if limit != "auto":
        if type(limit) is not int or not 1 <= limit <= 2:
            raise ValueError("Choose automatic, one or two concurrent research turns")
        result["concurrency"] = limit
    return result


def campaign_config(db, data, mode, prior=None):
    from . import catalog

    result = config(data, prior)
    keys = {"effort", "agent_models"}
    if keys.intersection(result):
        if mode != "subscription":
            raise ValueError("Research agent settings require a subscription campaign.")
        previous = execution.profiles(prior) if keys.intersection(prior or {}) else {}
        catalog.check_efforts(db, execution.profiles(result), previous)
    return result


def amount(data):
    n = data.get("budget")
    if type(n) is not int or not 0 <= n <= MAX:
        raise ValueError("invalid token budget")
    return n


def change(db, data, source, fixtures=False, *, project=None):
    name, action = data["name"], data["action"]
    request = str(uuid.UUID(data["request"]))
    if not re.fullmatch("[a-z][a-z0-9-]{0,62}", name):
        raise ValueError("invalid campaign name")
    discovery = action in ("preview-knowledge", "create-with-knowledge")
    if discovery:
        if fixtures or data.get("mode") != "subscription":
            raise ValueError("Select a connected repository.")
        action = "create"
    fingerprint = digest(encode(data))
    with db.transaction():
        # A create has no campaign row to lock yet. Serialize duplicate deliveries
        # by request ID, then check its payload before considering the revision.
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (request,))
        previous = db.execute(
            "SELECT changes FROM arc_audit WHERE request=%s", (request,)
        ).fetchone()
        if previous:
            if previous["changes"].get("request_digest") != fingerprint:
                raise ValueError("request already used")
            return previous["changes"]["result"]
        row = db.execute(
            f"SELECT {VISIBLE} FROM arc_campaign WHERE name=%s FOR UPDATE", (name,)
        ).fetchone()
        if "resources" in data and action != "configure":
            raise ValueError("configure resources only after enrollment")
        if action == "create":
            if row:
                raise ValueError("campaign exists")
            mode = data["mode"]
            if mode not in ("subscription", "fixture") or (
                mode == "fixture" and not fixtures
            ):
                raise ValueError("backend unavailable")
            repo = data["repository"]
            if not re.fullmatch(r"[a-zA-Z0-9_-]+/(?![.]{1,2}$)[a-zA-Z0-9._-]+", repo):
                raise ValueError("expected owner/repository")
            pin = data.get("package", "")
            if project is not None:
                if (mode != "subscription" or fixtures or pin or
                        set(project) != {"repository", "owner", "installation", "id", "head"} or
                        project["repository"] != repo or data.get("github_id") != project["id"] or
                        not all(re.fullmatch("[1-9][0-9]{0,18}", project[key])
                                for key in ("owner", "installation", "id")) or
                        not re.fullmatch("(?:[a-f0-9]{40})?", project["head"])):
                    raise ValueError("GitHub selection changed. Refresh and retry.")
                pin = project["head"]
            elif "github_id" in data:
                raise ValueError("GitHub access could not be verified. Refresh and retry.")
            elif mode == "subscription":
                if not re.fullmatch("[a-f0-9]{40}", pin):
                    raise ValueError("full project revision required")
                if not live.registration(name, repo.lower()):
                    raise ValueError(
                        "Verify GitHub App access and the registered repository before enrolling."
                    )
            if discovery:
                from .knowledge_import import onboarding
                if data["action"] == "preview-knowledge":
                    return onboarding(db, data, pin, project)
            blockers = []
            db.execute(
                """INSERT INTO arc_campaign(name,repository,package,mode,config,budget,spent,blockers,github_project)
                          VALUES (%s,%s,%s,%s,%s,%s,0,%s,%s)""",
                (
                    name,
                    repo.lower(),
                    pin if mode == "subscription" else "synthetic",
                    mode,
                    Jsonb(campaign_config(db, data, mode)),
                    amount(data),
                    Jsonb(blockers),
                    Jsonb(project) if project is not None else None,
                ),
            )
            if data.get("checks") is not None or data.get("paths"):
                created=db.execute("SELECT * FROM arc_campaign WHERE name=%s",(name,)).fetchone()
                if not project or execution.grant_for(created) is not None:
                    raise ValueError("This evaluator has a fixed grading contract.")
                cfg = dict(created["config"])
                if data.get("checks") is not None:
                    cfg["checks"] = checks.validate(data["checks"])
                if data.get("paths"):
                    cfg["paths"] = data["paths"]
                db.execute("UPDATE arc_campaign SET config=%s WHERE name=%s",(Jsonb(cfg),name))
            if discovery:
                onboarding(db, data, pin, project)
                db.execute(
                    "UPDATE arc_campaign SET discovery_status='complete' WHERE name=%s",
                    (name,),
                )
            elif (
                project
                and pin
                and data.get("auto_discovery", True)
                and os.getenv("ARC_ROUTED") == "1"
            ):
                db.execute(
                    "UPDATE arc_campaign SET discovery_status='pending' WHERE name=%s",
                    (name,),
                )
            if mode == "subscription":
                from .chat import attach
                attach(db,name,repo.lower(),project,amount(data),data.get("draft"))
            before = {}
        else:
            if row is None or row["revision"] != data["revision"]:
                raise ValueError("stale campaign, refresh before retry")
            before = {k: row[k] for k in ("desired", "config", "budget", "ceiling", "approved")}
            desired = row["desired"]
            if desired == "stopped":
                raise ValueError("campaign stopped")
            queued = False
            if row["activity"] == "queued" and action not in ("pause", "stop"):
                raise ValueError("Cancel the queued start before editing.")
            if action in ("retry-environment", "rollback-environment"):
                if fixtures or row["mode"] != "subscription" or set(data) != {"action","revision","request","name","epoch","build"}:
                    raise ValueError("Invalid environment control")
                result = environments.operator(db,name,data,os.getenv("ARC_SUBSCRIPTION_IMAGE"))
                audit(db,request,name,action,source,"",{"request_digest":fingerprint,"result":result})
                return result
            if action == "discover":
                if (
                    not row["github_project"]
                    or not row["package"]
                    or desired != "paused"
                    or active(db, name)
                    or row["discovery_status"] in ("pending", "complete")
                    or db.execute(
                        "SELECT 1 FROM arc_knowledge_import WHERE campaign=%s AND source='repository'",
                        (name,),
                    ).fetchone()
                ):
                    raise ValueError(
                        "Discovery requires a paused, idle repository without a previous import."
                    )
                db.execute(
                    "UPDATE arc_campaign SET discovery_status='pending' WHERE name=%s",
                    (name,),
                )
            elif action in ("configure", "budget"):
                if desired != "paused" or active(db, name):
                    raise ValueError("pause and drain before editing")
                if action == "configure":
                    previous = row["config"].get("resources", {})
                    prior = row["config"]
                    row["config"] = campaign_config(
                        db,
                        dict({"concurrency": prior.get("concurrency", "auto")}, **data),
                        row["mode"],
                        prior,
                    )
                    if ("checks" in data or "paths" in data) and execution.grant_for(row) is not None:
                        raise ValueError("This evaluator has a fixed grading contract.")
                    if row["mode"] == "subscription":
                        paths = data.get("paths", prior.get("paths"))
                        if paths is not None:
                            row["config"]["paths"] = paths
                        rules = data.get("checks", prior.get("checks"))
                        if rules is not None:
                            row["config"]["checks"] = checks.validate(rules)
                    if "resources" in data or previous:
                        update = data.get("resources", previous)
                        if row["mode"] != "subscription" or not isinstance(
                            update, dict
                        ):
                            raise ValueError("invalid resource overrides")
                        if update:
                            row["config"]["resources"] = update
                        reviewed = live.policy(row)
                        if "resources" in reviewed:
                            resources.check_quota(reviewed["resources"])
                    if (
                        "environment" in data
                        or "new_budget" not in data
                        or prior != row["config"]
                    ):
                        row["approved"] = None
                if action == "budget" or "new_budget" in data:
                    total = amount(
                        data if action == "budget" else {"budget": data["new_budget"]}
                    )
                    if total < row["spent"] + row["chat_reserved"]:
                        raise ValueError("budget below known usage")
                    updated = dict(row, budget=total)
                    # Historical receipt reconciliation needs the original measurement.
                    if row["unknowns"] == row["waived_unknowns"]:
                        updated["ceiling"] = None
                    if row["approved"] is not None and row["mode"] == "subscription":
                        # Generated policies include the total. Carry forward only a
                        # matching approval, never sign off on unrelated policy drift.
                        old = approval_digest(live.policy(row))
                        new_binding = approval_digest(live.policy(updated))
                        db.execute(
                            """UPDATE arc_campaign SET approval_binding=%s
                               WHERE name=%s AND approval_binding=%s""",
                            (new_binding, name, old),
                        )
                    row = updated
            elif action in ("approve", "resume"):
                if issue := setup_issue(db, row):
                    raise ValueError(issue)
                if (
                    desired != "paused"
                    or row["blockers"]
                    or row["unknowns"] != row["waived_unknowns"]
                    or active(db, name)
                    or (row["mode"] == "fixture" and not fixtures)
                    or (row["mode"] == "subscription" and not live.ready(row))
                ):
                    raise ValueError("campaign is not eligible")
                if row["spent"] >= min(
                    row["budget"], row["ceiling"] if row["ceiling"] is not None else MAX
                ):
                    raise ValueError("allowance exhausted")
                if row["mode"] == "subscription":
                    reviewed = live.policy(row)
                    if "resources" in reviewed:
                        resources.check_quota(reviewed["resources"])
                    binding = approval_digest(reviewed)
                    previous = db.execute(
                        "SELECT approval_binding FROM arc_campaign WHERE name=%s",
                        (name,),
                    ).fetchone()
                    if action == "resume" and previous["approval_binding"] != binding:
                        raise ValueError("policy changed, approve again")
                    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,1))", (row["github_project"]["id"] if row.get("github_project") else row["repository"],))
                    if db.execute(
                        """SELECT 1 FROM arc_campaign c WHERE (lower(repository)=lower(%s) OR github_project->>'id'=%s)
                            AND name<>%s AND (desired='running' OR activity='queued' OR EXISTS (SELECT 1 FROM arc_work
                            WHERE campaign=c.name AND state NOT IN ('finished','failed')))""",
                        (row["repository"], (row.get("github_project") or {}).get("id"), name),
                    ).fetchone():
                        queued = True
                    db.execute(
                        "UPDATE arc_campaign SET approval_binding=%s WHERE name=%s",
                        (binding, name),
                    )
                if action == "approve":
                    row["approved"] = row["revision"]
                elif row["approved"] is None:
                    raise ValueError("explicit approval required")
                if row["mode"] == "subscription":
                    # Explicit resume is an event even before the first dispatch.
                    graph.node(
                        db,
                        name,
                        "control",
                        action,
                        f"Operator requested {action}",
                        author="operator",
                        confidence="guidance",
                    )
                desired = "paused" if queued else "running"
            elif action in ("pause", "stop"):
                desired = "paused" if action == "pause" else "stopped"
            else:
                raise ValueError("unknown action")
            if action != "discover":
                activity = (
                    "queued" if queued else "draining" if active(db, name) else desired
                )
                db.execute(
                    """UPDATE arc_campaign SET config=%s,budget=%s,ceiling=%s,desired=%s,activity=%s,
                           approved=%s,revision=revision+1,updated=now(),retry_at=NULL,failures=0 WHERE name=%s""",
                    (
                        Jsonb(row["config"]),
                        row["budget"],
                        row["ceiling"],
                        desired,
                        activity,
                        row["approved"],
                        name,
                    ),
                )
                incidents.command(db, name, "running" if queued else desired)
        if action == "configure" and row["mode"] == "subscription":
            agenda.mission_change(
                db, name, prior.get("objective"), row["config"]["objective"], request
            )
        if action in ("create", "configure"):
            agenda.seed(db, name)
        new = db.execute(
            f"SELECT {VISIBLE} FROM arc_campaign WHERE name=%s", (name,)
        ).fetchone()
        after = {
            k: new[k]
            for k in (
                "desired",
                "config",
                "budget",
                "ceiling",
                "approved",
                "package",
                "repository",
                "mode",
            )
        }
        result = dict(
            new,
            updated=str(new["updated"]),
            last_turn=str(new["last_turn"]) if new["last_turn"] else None,
        )
        if "environment" in data:
            from . import agent_env

            if fixtures or action not in ("create", "configure") or new["mode"] != "subscription":
                raise ValueError("Agent environment requires a subscription campaign.")
            agent_env.bind(db, name, data["environment"],data.get("hosts"))
            after["hosts"] = data.get("hosts")
            after["environment"] = data["environment"]
        result.pop("evaluator_grant", None)
        if new["mode"] == "subscription" and new["github_project"] and action in ("create", "configure", "budget"):
            result["execution_policy"] = execution.summary(new)
            after["execution_policy"] = digest(encode(result["execution_policy"]))
        audit(
            db,
            request,
            name,
            action,
            source,
            "",
            {
                "before": before,
                "after": after,
                "revision": new["revision"],
                "request_digest": fingerprint,
                "result": result,
            },
        )
        return result


def active(db, name):
    return db.execute(
        """SELECT operation FROM arc_work WHERE campaign=%s
                      AND state NOT IN ('finished','failed')""",
        (name,),
    ).fetchone()


class Coordinator:
    """The session lock dies with this connection. Never reconnect under an old generation."""

    def __init__(self, db, release, backend, capacity=2):
        if not db.execute(
            "SELECT pg_try_advisory_lock(%s) AS held", (LEADER,)
        ).fetchone()["held"]:
            raise RuntimeError("another controller owns dispatch")
        self.db, self.release, self.backend, self.capacity = (
            db,
            release,
            backend,
            capacity,
        )
        self.generation = db.execute("""UPDATE arc_version SET generation=generation+1
                                      RETURNING generation""").fetchone()["generation"]

    def fence(self):
        row = self.db.execute(
            "SELECT generation FROM arc_version FOR UPDATE"
        ).fetchone()
        if row["generation"] != self.generation:
            raise RuntimeError("controller ownership lost")

    def promote(self):
        # Recheck under the same repository lock as interactive starts.
        row = self.db.execute("""SELECT * FROM arc_campaign c
            WHERE activity='queued' AND desired='paused' AND approved IS NOT NULL
            AND NOT EXISTS (SELECT FROM arc_campaign other WHERE (other.repository=c.repository OR other.github_project->>'id'=c.github_project->>'id')
                AND (other.desired='running' OR EXISTS (SELECT FROM arc_work w WHERE
                    w.campaign=other.name AND state NOT IN ('finished','failed'))))
            ORDER BY updated,name LIMIT 1 FOR UPDATE SKIP LOCKED""").fetchone()
        if not row:
            return
        self.db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,1))", (row["github_project"]["id"] if row.get("github_project") else row["repository"],))
        if self.db.execute("SELECT 1 FROM arc_campaign WHERE (repository=%s OR github_project->>'id'=%s) AND desired='running'",
                           (row["repository"], (row.get("github_project") or {}).get("id"))).fetchone():
            return
        valid = (live.ready(row)
                 and approval_digest(live.policy(row)) == row["approval_binding"])
        valid = valid and row["run_intent"] == "running"
        state = "running" if valid else "paused"
        self.db.execute("""UPDATE arc_campaign SET desired=%s,activity=%s,revision=revision+1,
            updated=now() WHERE name=%s""",(state,state if valid else "blocked",row["name"]))

    def reserve(self):
        with self.db.transaction():
            self.fence()
            if (
                self.db.execute(
                    """SELECT count(*) AS n FROM arc_work WHERE NOT evaluating AND state IN
                                ('reserved','dispatching','submitted')"""
                ).fetchone()["n"]
                >= self.capacity
            ):
                return
            if getattr(self.backend, "live", None):
                self.promote()
            candidates = self.db.execute(
                """SELECT * FROM arc_campaign c WHERE desired='running'
                AND c.activity NOT IN ('login_required','waiting_login') AND (c.retry_at IS NULL OR c.retry_at<=now())
                AND ((mode='fixture' AND %s) OR (mode='subscription' AND %s)) AND blockers='[]' AND unknowns=waived_unknowns AND approved IS NOT NULL
                AND spent+chat_reserved<least(budget,ceiling)
                AND NOT EXISTS (SELECT FROM arc_review r JOIN arc_work w USING(operation)
                       WHERE w.campaign=c.name AND r.publishing AND w.state<>'finished')
                ORDER BY last_turn NULLS FIRST,name FOR UPDATE SKIP LOCKED""",
                (
                    getattr(self.backend, "fixtures", True),
                    bool(getattr(self.backend, "live", None)),
                ),
            ).fetchall()
            for row in candidates:
                lane, amount, target = "fixture", 0, None
                if row["mode"] == "fixture":
                    if not active(self.db, row["name"]):
                        break
                    continue
                policy, _ = live.admission(row)
                if not policy or approval_digest(policy) != row["approval_binding"]:
                    if not active(self.db, row["name"]):
                        self.db.execute(
                            """UPDATE arc_campaign SET desired='paused',approved=NULL,
                           activity='blocked',revision=revision+1 WHERE name=%s""",
                            (row["name"],),
                        )
                    continue
                if (
                    row["identity_hold"]
                    or row["run_intent"] != "running"
                    or getattr(self, "paired_subject", None)
                    and row["run_subject"] != self.paired_subject
                ):
                    continue
                if not environments.ensure_base(self.db, row["name"], policy["image"]):
                    # Never start an old launcher after the fleet has moved on.
                    continue
                choice = scheduling.choose(self.db, row, policy)
                if not choice:
                    continue
                lane, target, origin, budget = choice
                amount = scheduling.estimate(self.db, row["name"], policy, budget, lane == "mastermind")
                if not amount:
                    if row["chat_reserved"] and budget + row[
                        "chat_reserved"
                    ] > 0:
                        continue
                    if not active(self.db, row["name"]):
                        self.db.execute(
                            """UPDATE arc_campaign SET desired='paused',approved=NULL,
                            activity='completed',run_intent='paused',revision=revision+1 WHERE name=%s""",
                            (row["name"],),
                        )
                    continue
                if lane == "mastermind":
                    previous = self.db.execute(
                        "SELECT seen,approval FROM arc_cursor WHERE campaign=%s",
                        (row["name"],),
                    ).fetchone()
                    notice = (
                        scheduling.signals(
                            self.db,
                            row,
                            previous["seen"],
                            not active(self.db, row["name"]),
                        )
                        if previous
                        else None
                    )
                    trigger = dict(
                        reason="approval"
                        if not previous or previous["approval"] != row["approved"]
                        else "review"
                    )
                    if notice:
                        trigger.update(reason=notice["kind"], source=notice["id"])
                    graph.wake(self.db, row)
                    self.db.execute(
                        "UPDATE arc_cursor SET prefer_worker=true WHERE campaign=%s",
                        (row["name"],),
                    )
                else:
                    self.db.execute(
                        "UPDATE arc_cursor SET prefer_worker=false WHERE campaign=%s",
                        (row["name"],),
                    )
                break
            else:
                return
            operation = uuid.uuid4()
            spec = dict(
                framework=self.release,
                package=row["package"],
                revision=row["approved"],
                config=row["config"],
                operation=str(operation),
                cost=1,
                executor=self.backend.identity,
            )
            if row["mode"] == "subscription":
                spec.pop("cost")
                spec.pop("executor")
                spec["live"] = policy
                spec["agenda"] = agenda.pin(self.db, row["name"])
                spec["evaluators"] = assessment.catalog(self.db, row["name"], policy)
                spec["environment"] = environments.pin(
                    self.db, row["name"], policy["image"], lane
                )
                if target:
                    spec.update(
                        planner=str(origin["operation"]), snapshot=origin["snapshot"]
                    )
                spec["turn_reserve"] = amount
                spec["package"] = spec["live"]["package"]
                spec["intent_epoch"] = row["intent_epoch"]
                spec["coordination"] = "mcp-v1"
                spec["director_version"] = 7
                watermark = self.db.execute(
                    "SELECT seen FROM arc_cursor WHERE campaign=%s", (row["name"],)
                ).fetchone()
                spec["wake"] = dict(
                    trigger if not target else dict(reason="assignment", source=target),
                    through=watermark["seen"] if watermark else 0,
                )
            elif row["config"]["model"] == "native-sandbox":
                agent = getattr(self.backend, "agent", None)
                if agent is None:
                    self.db.execute(
                        """UPDATE arc_campaign SET desired='paused',activity='blocked',
                          blockers=blockers||%s,revision=revision+1 WHERE name=%s""",
                        (Jsonb(["sandbox backend unavailable"]), row["name"]),
                    )
                    return
                spec["agent"] = agent.identity
            self.db.execute(
                """INSERT INTO arc_work(operation,campaign,generation,spec,state,lane,reserved_tokens)
                             VALUES (%s,%s,%s,%s,'reserved',%s,%s)""",
                (operation, row["name"], self.generation, Jsonb(spec), lane, amount),
            )
            if row["mode"] == "subscription" and lane == "mastermind":
                self.db.execute(
                    """UPDATE arc_agenda SET waiting=NULL,
                    review_operation=CASE WHEN material_signal>=0
                      THEN %s ELSE NULL END, material_signal=cursor.seen
                    FROM arc_cursor cursor WHERE arc_agenda.campaign=cursor.campaign
                    AND arc_agenda.campaign=%s""",
                    (operation, row["name"]),
                )
            if target:
                work = dict(operation=operation, campaign=row["name"], spec=spec)
                live.assign(self.db, work, row, target)
            self.db.execute(
                "UPDATE arc_campaign SET last_turn=now(),activity='reserved' WHERE name=%s",
                (row["name"],),
            )
            return operation

    def reconcile(self, op):
        row = self.db.execute(
            "SELECT state,spec FROM arc_work WHERE operation=%s", (op,)
        ).fetchone()
        if row and "live" in row["spec"]:
            if getattr(self.backend, "live", None):
                if "promotion" in row["spec"]:
                    from . import qualification

                    qualification.advance(self, op, self.backend.live)
                else:
                    self.backend.live.reconcile(self, op)
            return
        if row and row["state"] == "reserved" and "agent" in row["spec"]:
            from .native import advance

            if not getattr(self.backend, "agent", None) or not advance(self, op):
                return
        with self.db.transaction():
            self.fence()
            owner = lock_owner(self.db, op)
            work = self.db.execute(
                "SELECT * FROM arc_work WHERE operation=%s FOR NO KEY UPDATE", (op,)
            ).fetchone()
            if not work or work["state"] in ("unknown", "failed", "finished"):
                return
            spec = work["spec"]
            name = work["campaign"]
            if work["state"] == "reserved":
                if owner["desired"] != "running":
                    self.db.execute(
                        "UPDATE arc_work SET state='failed',updated=now() WHERE operation=%s",
                        (op,),
                    )
                    self.db.execute(
                        "UPDATE arc_campaign SET activity=desired,updated=now() WHERE name=%s",
                        (name,),
                    )
                    return
                self.db.execute(
                    "UPDATE arc_work SET state='dispatching',updated=now() WHERE operation=%s",
                    (op,),
                )
        # Only the process that committed the initial dispatch intent may submit.
        # Recovery looks up that exact operation and never creates a replacement.
        original = work["job_uid"]
        if work["state"] == "reserved":
            original = self.backend.submit(spec)
        outcome, result = self.backend.observe(spec)
        if original and result.get("job_uid") != original:
            outcome, result = "unknown", {}
        if outcome not in ("submitted", "unknown", "finished", "failed"):
            raise ValueError("invalid outcome")
        with self.db.transaction():
            self.fence()
            row = self.db.execute(
                "SELECT * FROM arc_campaign WHERE name=%s FOR UPDATE", (name,)
            ).fetchone()
            evidence = None
            if outcome == "finished":
                if result.get("operation") != str(op) or result.get("spec") != digest(
                    encode(spec)
                ):
                    raise ValueError("receipt binding mismatch")
                if "agent" in spec:
                    turns = self.db.execute(
                        """SELECT role,receipt FROM arc_turn
                        WHERE operation=%s AND state='finished'""",
                        (op,),
                    ).fetchall()
                    result["turns"] = {r["role"]: r["receipt"] for r in turns}
                    if set(result["turns"]) != {"mastermind", "worker"}:
                        raise ValueError("missing agent receipt")
                evidence = store(self.db, encode(result))
                self.db.execute(
                    "INSERT INTO arc_usage VALUES (%s,%s,'fixture',%s,%s)",
                    (name, str(op), spec["cost"], Jsonb(result)),
                )
                used = row["spent"] + spec["cost"]
                done = used >= row["budget"]
                state = row["desired"]
                if done and state != "stopped":
                    state = "paused"
                self.db.execute(
                    """UPDATE arc_campaign SET spent=%s,desired=%s,activity=%s,
                    approved=CASE WHEN %s THEN NULL ELSE approved END,revision=revision+1,updated=now()
                    WHERE name=%s""",
                    (
                        used,
                        state,
                        "completed" if done and state != "stopped" else state,
                        done,
                        name,
                    ),
                )
            elif outcome in ("unknown", "failed"):
                self.db.execute(
                    """UPDATE arc_campaign SET desired=CASE WHEN desired='stopped' THEN desired
                    ELSE 'paused' END,activity='blocked',blockers=blockers||%s,
                    revision=revision+1,updated=now() WHERE name=%s""",
                    (Jsonb([f"{op} {outcome}, reconcile before retry"]), name),
                )
            else:
                self.db.execute(
                    """UPDATE arc_campaign SET activity=CASE WHEN desired='running'
                    THEN 'evaluating' ELSE 'draining' END WHERE name=%s""",
                    (name,),
                )
            self.db.execute(
                """UPDATE arc_work SET state=%s,evidence=%s,job_uid=%s,updated=now()
                            WHERE operation=%s""",
                (outcome, evidence, original or result.get("job_uid"), op),
            )

    def tick(self):
        from . import catalog, recovery

        try:
            recovering = recovery.tick(self) or catalog.tick(self)
        except OSError:
            recovering = True
        outstanding = self.db.execute(
            """SELECT operation FROM arc_work WHERE state IN
                                     ('reserved','dispatching','submitted') AND (retry_at IS NULL OR retry_at<=now()) ORDER BY created"""
        ).fetchall()
        for row in outstanding:
            try:
                self.reconcile(row["operation"])
            except OSError:
                # Transport unavailable. A later observation must resolve delivery.
                continue
        if self.db.execute("""UPDATE arc_campaign SET activity='waiting_login'
                WHERE activity='login_required' AND desired='running'
                RETURNING name""").fetchone():
            return "login_required"
        if not recovering:
            self.reserve()
        if getattr(self.backend, "live", None):
            from .retention import sweep_one
            try:
                sweep_one(self.db, self.backend.live)
            except (ValueError, OSError):
                # Keep unverified claims intact. Capacity may wait for the next sweep.
                pass
