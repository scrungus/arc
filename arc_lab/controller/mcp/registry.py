"""Wire contract shared by the trusted controller and the stdio bridge."""

import copy
import hashlib
import re
import json
import sys

RESEARCH = ("mastermind", "worker", "analist")
VOTERS = ("mastermind", "analist")
DIRECTOR = ("mastermind",)
WORKER = ("worker", "analist")
TOOLS = {}
ID = dict(type="integer", minimum=1, maximum=2**63 - 1)
OFFSET = dict(ID, minimum=0)
TEXT = dict(type="string", minLength=1, maxLength=12000)
NAME = dict(TEXT, maxLength=300)
IDS = dict(type="array", items=ID, maxItems=16)
PRIORITY = dict(type="integer", minimum=-1000, maximum=1000)
LINKS = dict(
    type="array",
    maxItems=24,
    items=dict(
        type="object",
        properties=dict(target=ID, relation=dict(NAME, maxLength=48)),
        required=["target", "relation"],
        additionalProperties=False,
    ),
)


def output_schema(name, write):
    if name.startswith("repository."):
        fields = dict(
            revision="string",
            entries="array",
            next_offset=["integer", "null"],
            total="integer",
            scanned="integer",
            path="string",
            text="string",
            line="integer",
        )
    elif name == "tools.batch":
        fields = dict(results="array")
    elif name == "tools.search":
        fields = dict(capabilities="array", next_offset=["integer", "null"])
    elif name.startswith("environment."):
        fields = dict(
            sources="array",
            remedy="string",
            status="string",
            epoch="integer",
            inventory="array",
            tools="array",
            builds="array",
            build="string",
            replacement=["string", "null"],
            userspace=["string", "null"],
            parent_epoch="integer",
            active="boolean",
            requirements="array",
            state="string",
            failure=["string", "null"],
            author="string",
            reason="string",
        )
    elif name == "agents.list":
        fields = dict(agents="array", inference="object")
    elif name == "campaign.capacity":
        fields = dict(
            waiting=["string", "null"],
            budget="integer",
            ceiling=["integer", "null"],
            spent="integer",
            reserved="integer",
            available="integer",
            inference="object",
            evaluations="object",
        )
    elif name.startswith(("knowledge.", "observations.")):
        if write:
            fields = dict(status="string", unmet="array")
        elif name.endswith(".read"):
            fields = dict(record="object")
        else:
            fields = dict(
                items="array", next_before=["integer", "null"], unavailable="string"
            )
    elif write:
        fields = dict(
            status="string",
            id="integer",
            revision="integer",
            attention="string",
            overlaps="array",
        )
    elif name == "evaluators.inspect":
        fields = dict(
            method="object", proposals="array", next_before=["integer", "null"]
        )
    elif name == "investigations.list":
        fields = dict(
            items="array", next_before=["integer", "null"], snapshot="integer"
        )
    elif name == "artifacts.list":
        fields = dict(files="array", next_before=["integer", "null"])
    elif name == "artifacts.read":
        fields = dict(text="string", next_offset=["integer", "null"])
    elif name == "research.get_implementation":
        fields = dict(
            paths="array",
            deleted="boolean",
            text="string",
            next_offset=["integer", "null"],
        )
    elif name == "research.compare_results":
        fields = dict(
            results="array", mismatched="array", missing="array", warning="string"
        )
    else:
        fields = dict(
            matches="array",
            node="object",
            artifact=["object", "null"],
            provenance="object",
            file_count="integer",
            edges="array",
            next_offset="integer",
            next_before="integer",
            edges_truncated="boolean",
            retry_neighbours="boolean",
        )
    return dict(
        type="object",
        properties={k: dict(type=v) for k, v in fields.items()},
        additionalProperties=False,
    )


def define(name, description, fields, required=(), roles=RESEARCH, write=False):
    if write:
        fields = dict(fields, request_id=dict(NAME, maxLength=96))
        required = (*required, "request_id")
        description += (
            " Use a unique request_id. Retry identical requests with the same ID."
        )
    schema = dict(
        type="object",
        properties=fields,
        required=list(required),
        additionalProperties=False,
    )
    TOOLS[name] = (
        roles,
        write,
        dict(
            name=name,
            description=description,
            inputSchema=schema,
            outputSchema=output_schema(name, write),
        ),
    )


define(
    "research.search",
    "Search campaign history. Continue with next_before.",
    dict(query=dict(TEXT, maxLength=500), before=ID),
    ["query"],
)
for name, desc, args in (
    (
        "get_node",
        "Read a research node. Continue with next_offset.",
        dict(offset=OFFSET),
    ),
    (
        "get_related",
        "Traverse links to a research node. Continue with next_before.",
        dict(before=ID),
    ),
    ("get_evidence", "Read permitted provenance and verdict for a node.", {}),
    (
        "get_implementation",
        "List changed paths or read a scoped text change by path.",
        dict(path=NAME, offset=OFFSET),
    ),
):
    define("research." + name, desc, dict(node=ID, **args), ["node"])
define(
    "research.compare_results",
    "Compare two evaluation verdicts and flag incompatible inputs.",
    dict(left=ID, right=ID),
    ["left", "right"],
)
TARGETS = dict(type="array", items=dict(NAME, maxLength=160), maxItems=6)
CATEGORY = dict(NAME, enum=["invalidated_assumption", "execution_blocked"])
WAKE = dict(
    type="object",
    properties=dict(
        on_completion=dict(type="boolean"),
        early_escalations=dict(type="array", items=CATEGORY, maxItems=2),
        batch=dict(NAME, maxLength=64),
    ),
    required=[],
    additionalProperties=False,
)
ESCALATION = dict(
    type="object",
    properties=dict(category=CATEGORY, affects=IDS, reason=NAME),
    required=["category", "affects", "reason"],
    additionalProperties=False,
)
define(
    "agents.list",
    "List this campaign's active roles, assignments, cancellation and slot usage.",
    {},
)
define(
    "campaign.capacity",
    "Read this campaign's available tokens, reservations and slot limits. No reservation is made.",
    {},
    roles=VOTERS,
)
define(
    "investigations.check_overlap",
    "Find related work before queuing. Compare deterministic hints and reuse relevant evidence.",
    dict(title=NAME, targets=TARGETS, hypothesis_ids=IDS, artifact_ids=IDS),
    ["title"],
)
define(
    "investigations.cancel",
    "Cancel queued work or request a cooperative drain. The original charge still settles.",
    dict(id=ID, expected_revision=OFFSET, reason=NAME),
    ["id", "expected_revision", "reason"],
    DIRECTOR,
    True,
)
define(
    "investigations.list",
    "List work and revisions, newest first.",
    dict(before=ID, status=NAME, snapshot=OFFSET),
)
define(
    "artifacts.list",
    "List supporting files attached to a worker report.",
    dict(report_id=ID, before=ID),
    ["report_id"],
)
define(
    "artifacts.read",
    "Read an untrusted text excerpt by output ID. Offsets count characters.",
    dict(id=ID, offset=OFFSET, limit=dict(ID, maximum=4096)),
    ["id"],
)
define(
    "artifacts.cite_input",
    "Cite a sealed handoff file after successful completion.",
    dict(name=NAME),
    ["name"],
    WORKER,
    True,
)
for kind in (
    "finding",
    "question",
    "hypothesis",
    "decision",
    "failed_approach",
    "summary",
):
    define(
        "research.record_" + kind,
        "Record a "
        + kind.replace("_", " ")
        + " with optional links to existing nodes.",
        dict(
            title=NAME,
            body=TEXT,
            links=LINKS,
            **({"escalation": ESCALATION} if kind == "finding" else {})
        ),
        ["title", "body"],
        DIRECTOR if kind == "summary" else RESEARCH,
        True,
    )
REQUIREMENTS = dict(type="array", items=dict(NAME, maxLength=129), maxItems=8)
BUILD = dict(NAME, maxLength=36)
CALL = dict(
    type="object",
    properties=dict(name=NAME, arguments=TEXT),
    required=["name", "arguments"],
    additionalProperties=False,
)
define(
    "tools.batch",
    "Read up to six independent research or knowledge queries. Encode each arguments object as JSON. Results in order. Retry omitted entries individually.",
    dict(reads=dict(type="array", items=CALL, minItems=1, maxItems=6)),
    ["reads"],
)
define(
    "tools.search",
    "Discover available tools, restrictions and next actions. Select an exact tool name for its input schema.",
    dict(query=NAME, offset=OFFSET),
)
define(
    "environment.inspect", "List active campaign tools, epoch and recent builds.", {}
)
define(
    "environment.search", "Find approved exact tool@version entries.", dict(query=NAME)
)
define("environment.status", "Inspect a campaign build.", dict(build=BUILD), ["build"])
define(
    "environment.request",
    "Request verified tools for future campaign operations. Use the current epoch and exact catalog entries, pip-name@1.2.3 or npm-name@1.2.3. Public packages require their registry hosts in the campaign grant. Do not poll.",
    dict(requirements=REQUIREMENTS, epoch=OFFSET, reason=NAME),
    ["requirements", "epoch", "reason"],
    write=True,
)
define(
    "environment.yield_for_environment",
    "Finish the current investigation turn and resume after this build. Only when all external effects are settled. Record completed steps and instructions without secrets, then end the turn.",
    dict(
        build=BUILD,
        completed=dict(TEXT, maxLength=2000),
        resume=dict(TEXT, maxLength=2000),
        effects=dict(NAME, enum=["settled"]),
    ),
    ["build", "completed", "resume", "effects"],
    WORKER,
    True,
)
define(
    "environment.retry",
    "Retry a transient fetch or timeout failure.",
    dict(build=BUILD, epoch=OFFSET, reason=NAME),
    ["build", "epoch", "reason"],
    write=True,
)
define(
    "investigations.create",
    "Queue asynchronous work or propose a worker follow-up. Do not wait for completion. For expected_output=experiment supply experiment question, inputs, protocol and novelty. Set wake_policy.batch to group completion reviews. Early escalations require explicit permission.",
    dict(
        title=NAME,
        body=TEXT,
        reason=TEXT,
        priority=PRIORITY,
        targets=TARGETS,
        experiment=dict(
            type="object",
            properties=dict(
                question=NAME,
                inputs=NAME,
                protocol=NAME,
                novelty=NAME,
                method=ID,
            ),
            required=["question", "inputs", "protocol", "novelty"],
            additionalProperties=False,
        ),
        depends_on=IDS,
        environment_requirements=REQUIREMENTS,
        wake_policy=WAKE,
        expected_output=dict(
            NAME,
            enum=[
                "report",
                "implementation",
                "experiment",
                "replication",
                "integration",
            ],
        ),
        lineage=ID,
        replicates=ID,
        combine=IDS,
        links=LINKS,
        artifact_ids=dict(IDS, maxItems=64),
    ),
    ["title", "body"],
    write=True,
)
define(
    "investigations.reprioritise",
    "Change queued priority at the listed revision.",
    dict(id=ID, expected_revision=OFFSET, priority=PRIORITY),
    ["id", "expected_revision", "priority"],
    DIRECTOR,
    True,
)
define(
    "investigations.exhaust",
    "Close a queued direction at the listed revision.",
    dict(id=ID, expected_revision=OFFSET, body=TEXT),
    ["id", "expected_revision", "body"],
    DIRECTOR,
    True,
)
define(
    "goals.review",
    "Review a goal at most once per turn. Skip for simple delegation. Cite only evaluations, reports, findings or measurements. For a new goal give question, criterion, decision, novelty and cost. For needs_direction give a question and options.",
    dict(
        revision=ID,
        reason=TEXT,
        evidence=IDS,
        question=NAME,
        criterion=NAME,
        decision=NAME,
        novelty=NAME,
        cost=NAME,
        options=dict(
            anyOf=[TEXT, dict(type="array", items=NAME, minItems=1, maxItems=8)]
        ),
        assessment=dict(
            type="object",
            properties=dict(
                source=dict(NAME, enum=["primary", "validated"]),
                method=ID,
                criterion=NAME,
            ),
            required=["source", "criterion"],
            additionalProperties=False,
        ),
        missing_evaluator=NAME,
        next_method=dict(anyOf=[dict(NAME, enum=["primary"]), ID]),
        next_goal=ID,
        backlog=dict(
            type="array",
            maxItems=3,
            items=dict(
                type="object",
                properties=dict(
                    question=NAME,
                    criterion=NAME,
                    decision=NAME,
                    novelty=NAME,
                    cost=NAME,
                ),
                required=["question", "criterion", "decision", "novelty", "cost"],
                additionalProperties=False,
            ),
        ),
        revisit=NAME,
        outcome=dict(
            NAME, enum=["retain", "achieved", "disproved", "exhausted", "deferred"]
        ),
        disposition=dict(NAME, enum=["continue", "await_result", "needs_direction"]),
    ),
    ["revision", "reason", "outcome", "disposition"],
    DIRECTOR,
    True,
)
define(
    "upstream.recommend",
    "Recommend an action against the observed upstream revision on successful completion.",
    dict(
        choice=dict(NAME, enum=["merge", "adapt", "delegate", "defer"]),
        main=NAME,
        body=TEXT,
    ),
    ["choice", "main", "body"],
    DIRECTOR,
    True,
)


def profile(role, spec):
    # Only the controller can assign an Analist investigation to a worker transport.
    return (
        "analist" if role == "worker" and spec.get("methodology") == "analist" else role
    )


define(
    "measurements.propose",
    "Measure a retained implementation on a report-only turn. Reuse a validated method ID, supply a check with controls, or give a registered workload size.",
    dict(
        implementation=ID,
        method=ID,
        size=dict(ID, minimum=8, maximum=256),
        check=dict(
            type="object",
            properties=dict(
                path=NAME,
                test=dict(NAME, enum=["contains", "equals", "excludes", "json-equals"]),
                value=TEXT,
                positive=TEXT,
                negative=TEXT,
            ),
            required=["path", "test", "value", "positive", "negative"],
            additionalProperties=False,
        ),
        hypothesis=NAME,
        falsifier=NAME,
    ),
    ["implementation", "hypothesis", "falsifier"],
    WORKER,
    True,
)
define(
    "evaluations.request_final",
    "Nominate a retained implementation for primary grading instead of assigning a worker.",
    dict(implementation=ID, reason=NAME),
    ["implementation", "reason"],
    DIRECTOR,
    True,
)
define(
    "methodology.commission",
    "Commission a bounded methodology investigation. The mastermind commissions the analist. The analist commissions a worker.",
    dict(title=NAME, body=TEXT, target=ID),
    ["title", "body", "target"],
    VOTERS,
    True,
)
define(
    "evaluators.inspect",
    "Read an evaluator version, current tier, proposals and votes. Continue with next_before.",
    dict(evaluator=ID, before=ID),
    ["evaluator"],
    RESEARCH,
)
define(
    "evaluators.propose",
    "Open a promotion or demotion for a measured evaluator. Use the measurement node ID.",
    dict(measurement=ID, action=dict(NAME, enum=["promote", "demote"]), reason=NAME),
    ["measurement", "action", "reason"],
    ("analist",),
    True,
)
define(
    "evaluators.vote",
    "Vote on the exact reviewed transition. Both roles must approve.",
    dict(proposal_id=ID, decision=dict(NAME, enum=["approve", "reject"]), reason=NAME),
    ["proposal_id", "decision", "reason"],
    VOTERS,
    True,
)
define(
    "evaluators.flag",
    "Request integrity review for an evaluator.",
    dict(evaluator=ID, reason=NAME),
    ["evaluator", "reason"],
    VOTERS,
    True,
)


TYPES = [
    "observation",
    "fact",
    "constraint",
    "result",
    "finding",
    "hypothesis",
    "theory",
    "heuristic",
    "question",
    "assertion",
]
STATES = [
    "proposed",
    "supported",
    "corroborated",
    "validated",
    "disputed",
    "stale",
    "withdrawn",
]
RULES = {
    k: dict(ID, maximum=1000 if k == "seeds" else IDS["maxItems"])
    for k in ("executions", "seeds", "datasets", "methods", "environments")
}
RULES["controls"] = dict(type="array", maxItems=8, items=NAME)
RULES["variation"] = dict(
    NAME, enum=["seeds", "datasets", "methods", "environments", "repeatability"]
)


define(
    "campaign.update_briefing",
    "Refresh your own campaign assessment after a successful turn. Cite campaign record IDs. Only the Analist may mark reviewed sources from the assessment queue. This never validates a claim.",
    dict(
        headline=dict(NAME, maxLength=120),
        assessment=dict(TEXT, maxLength=750),
        next_step=NAME,
        sources=IDS,
        reviewed=IDS,
        concern=NAME,
    ),
    ["headline", "assessment", "next_step", "sources"],
    VOTERS,
    True,
)


def knowledge_tools():
    search = dict(query=NAME, before=ID)
    target = dict(id=ID, expected_revision=ID, reason=NAME)
    for name, desc, fields, required in [
        (
            "knowledge.search",
            "Search claims by subject, text, status or related claim. Treat leads and warnings separately.",
            dict(
                search,
                queue=dict(NAME, enum=["review"]),
                origin=dict(NAME, enum=["research", "import"]),
                status=dict(NAME, enum=STATES),
                subject=NAME,
                related=ID,
                type=dict(NAME, enum=TYPES),
            ),
            [],
        ),
        (
            "knowledge.read",
            "Inspect a claim, evidence checks, dependencies and pending reviews.",
            dict(id=ID, revision=ID),
            ["id"],
        ),
        (
            "observations.search",
            "Search settled, permitted tool events. Continue using next_before.",
            dict(search, source=ID, investigation=ID, base=NAME),
            [],
        ),
        (
            "observations.inspect",
            "Inspect nearby permitted events from the same settled source.",
            dict(id=ID, before=dict(OFFSET, maximum=8), after=dict(OFFSET, maximum=8)),
            ["id"],
        ),
    ]:
        define(name, desc, fields, required, RESEARCH)
    define(
        "knowledge.propose_update",
        "Propose a scoped claim or a revision. Cite exploration node IDs as evidence. No self-validation.",
        dict(
            subject=NAME,
            claim=dict(TEXT, maxLength=1600),
            type=dict(NAME, enum=TYPES),
            conditions=NAME,
            source=NAME,
            reason=NAME,
            evidence_ids=IDS,
            dependencies=dict(IDS, maxItems=6),
            target_id=ID,
            expected_revision=ID,
            review_days=dict(ID, maximum=3650),
        ),
        ["subject", "claim", "type", "conditions", "reason", "evidence_ids"],
        RESEARCH,
        True,
    )
    define(
        "knowledge.challenge",
        "Open a review without spending or withdrawing the finding.",
        dict(target, evidence_ids=IDS, suggested_test=NAME),
        list(target),
        RESEARCH,
        True,
    )
    define(
        "knowledge.plan_validation",
        "Precommit additional evidence requirements for a finding before new runs.",
        dict(target, **RULES),
        [*target, "variation", "executions"],
        ("analist",),
        True,
    )
    define(
        "knowledge.review",
        "Review the exact revision. Supply complete evidence for validation. A pending correction is applied only on validation.",
        dict(
            target,
            evidence_ids=IDS,
            decision=dict(
                NAME, enum=["validate", "dispute", "defer", "reject", "withdraw"]
            ),
        ),
        [*target, "decision", "evidence_ids"],
        ("analist",),
        True,
    )


knowledge_tools()


define(
    "repository.list",
    "List readable files and directories at root or path. Follow next_offset for more.",
    dict(path=NAME, offset=OFFSET, full=dict(type="boolean")),
)
define(
    "repository.read",
    "Read a text file by exact path. Offset and limit count characters.",
    dict(
        path=NAME,
        offset=OFFSET,
        limit=dict(ID, maximum=5000),
        full=dict(type="boolean"),
    ),
    ("path",),
)
define(
    "repository.search",
    "Literal path search. For content=true search a page of files under path, first matching line per file. Follow next_offset even on empty pages.",
    dict(
        query=NAME,
        content=dict(type="boolean"),
        path=NAME,
        offset=OFFSET,
        full=dict(type="boolean"),
    ),
    ("query",),
)
define(
    "repository.history",
    "Browse recent first-parent commits of the pinned revision.",
    dict(offset=OFFSET),
)
REPO_READS = frozenset(n for n in TOOLS if n.startswith("repository."))
CHAT_READS = REPO_READS | frozenset(
    {
        "tools.search",
        "research.search",
        "research.get_node",
        "research.get_related",
        "research.get_evidence",
        "research.compare_results",
        "investigations.list",
        "artifacts.list",
        "artifacts.read",
    }
)
CHAT_KNOWLEDGE = frozenset(
    {
        "knowledge.search",
        "knowledge.read",
        "observations.search",
        "observations.inspect",
    }
)


def chat_allowed(role, name):
    if role == "chat_draft":
        return name in REPO_READS or name == "tools.search"
    return (
        name in CHAT_READS
        or name in ("environment.search", "environment.inspect", "environment.status")
        or role == "chat_knowledge"
        and name in CHAT_KNOWLEDGE
    )


def catalog(role):
    if role in ("chat", "chat_knowledge", "chat_draft"):
        return [
            copy.deepcopy(spec)
            for name, (_, write, spec) in TOOLS.items()
            if not write and chat_allowed(role, name)
        ]

    tools = [copy.deepcopy(spec) for roles, _, spec in TOOLS.values() if role in roles]
    if role in WORKER:
        for spec in tools:
            if spec["name"] == "investigations.create":
                fields = spec["inputSchema"]["properties"]
                for field in (
                    "priority",
                    "experiment",
                    "artifact_ids",
                    "combine",
                    "reason",
                    "wake_policy",
                    "depends_on",
                    "environment_requirements",
                    "targets",
                    "expected_output",
                ):
                    fields.pop(field)
    return tools


def discover(role, args, packages=()):
    query = args.get("query", "").casefold()
    start = args.get("offset", 0)
    rows = list(packages)
    for tool in catalog(role):
        name = tool["name"]
        if query in (name + " " + tool["description"]).casefold():
            entry = dict(
                name=name, availability="remote", action=tool["description"][:240]
            )
            if query == name:
                entry["schema"] = tool["inputSchema"]
            rows.append(entry)
    if role != "chat_draft":
        for name, service in (
            ("context7", "public documentation"),
            ("web.search", "public web"),
            ("papers.search", "research papers"),
            ("github.review", "issues, pull requests and CI"),
            ("grm.batch", "GPU batch submission and monitoring"),
        ):
            if query in (name + " " + service).casefold():
                rows.append(
                    dict(
                        name=name,
                        availability="restricted",
                        action="Requires an authorised " + service + " integration.",
                    )
                )
    rows.sort(key=lambda row: (row["name"] != query, row["name"]))
    return dict(
        capabilities=rows[start : start + 12],
        next_offset=start + 12 if start + 12 < len(rows) else None,
    )


def contract():
    data = json.dumps(
        [catalog(role) for role in RESEARCH],
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(data.encode()).hexdigest()


def validate(schema, value):
    if "anyOf" in schema:
        for choice in schema["anyOf"]:
            try:
                return validate(choice, value)
            except ValueError:
                continue
        raise ValueError("invalid alternative")
    kind = schema["type"]
    if kind == "null":
        if value is not None:
            raise ValueError("expected null")
    elif kind == "object":
        fields = schema["properties"]
        if (
            type(value) is not dict
            or value.keys() - fields.keys()
            or not set(schema["required"]) <= value.keys()
        ):
            raise ValueError("invalid fields")
        for k, v in value.items():
            validate(fields[k], v)
    elif kind == "array":
        if type(value) is not list or not schema.get("minItems", 0) <= len(value) <= schema["maxItems"]:
            raise ValueError("invalid array")
        for v in value:
            validate(schema["items"], v)
    elif kind == "boolean":
        if type(value) is not bool:
            raise ValueError("invalid boolean")
    elif kind == "integer":
        if (
            type(value) is not int
            or not schema["minimum"] <= value <= schema["maximum"]
        ):
            raise ValueError("invalid integer")
    elif (
        type(value) is not str
        or not value.strip()
        or "\x00" in value
        or len(value) > schema["maxLength"]
        or ("enum" in schema and value not in schema["enum"])
        or ("pattern" in schema and not re.fullmatch(schema["pattern"], value))
    ):
        raise ValueError("invalid text")
    else:
        value.encode()


def check(role, name, args):
    if role in ("chat", "chat_knowledge", "chat_draft"):
        if not chat_allowed(role, name) or TOOLS[name][1]:
            raise ValueError("tool unavailable")
        role = "mastermind"
    if name not in TOOLS or role not in TOOLS[name][0]:
        raise ValueError("tool unavailable")
    _, write, spec = TOOLS[name]
    validate(spec["inputSchema"], args)
    if (
        name == "measurements.propose"
        and len(args.keys() & {"check", "size", "method"}) != 1
    ):
        raise ValueError("Supply exactly one check, workload size or validated method.")
    if (
        role in WORKER
        and name == "investigations.create"
        and args.keys()
        & {
            "experiment",
            "artifact_ids",
            "priority",
            "combine",
            "reason",
            "wake_policy",
            "depends_on",
            "environment_requirements",
            "targets",
            "expected_output",
        }
    ):
        raise ValueError("director only")
    return write


COMMON = {
    "tools.search",
    "tools.batch",
    "research.search",
    "research.get_node",
    "research.get_evidence",
    "knowledge.search",
    "knowledge.read",
    "investigations.check_overlap",
    "goals.review",
    "research.record_finding",
    "measurements.propose",
    "repository.read",
    "repository.search",
    "repository.list",
}


def advertised(role):
    tools = catalog(role)
    if role not in RESEARCH:
        return tools
    return [t for t in tools if t["name"] in COMMON] + [
        dict(
            name="tools.invoke",
            description="Run an authorised ARC tool by exact name. Use tools.search for its schema. Supply arguments as a JSON object encoded as a string.",
            inputSchema=CALL,
            outputSchema=dict(type="object", properties={}, additionalProperties=True),
        )
    ]


def unpack(role, call):
    validate(CALL, call)
    name, args = call["name"], json.loads(call["arguments"])
    check(role, name, args)
    return name, args


def launcher(role):
    names = [item["name"] for item in advertised(role)]
    settings = [
        "command=" + json.dumps(sys.executable),
        (
            'args=["-I","-B","/opt/arc/mcp_stdio.py","chat"]'
            if role in ("chat", "chat_knowledge", "chat_draft")
            else 'args=["-I","-B","/opt/arc/mcp_stdio.py"]'
        ),
        "required=true",
        "enabled_tools=" + json.dumps(names),
    ]
    # Assign the table as one TOML value. Dots in tool names are literal.
    settings.append(
        "tools={"
        + ",".join(json.dumps(n) + '={approval_mode="approve"}' for n in names)
        + "}"
    )
    return [arg for setting in settings for arg in ("-c", "mcp_servers.arc." + setting)]
