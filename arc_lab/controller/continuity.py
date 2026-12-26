"""Controller lineage selection and private, single-consumer research histories."""

import hashlib
import json
import re
import time
from pathlib import Path

from . import session


def fingerprint(value):
    return hashlib.sha256(session.encode(value)).hexdigest()


def bind(db, campaign, work, request):
    """Only confirmed, charged jobs can nominate a parent. No history enters SQL."""
    packet, spec = request["packet"], work["spec"]
    role = packet.get("response_role")
    plan = packet.get("plan", {})
    meta = plan.get("metadata", {})
    if (
        not role
        or spec.get("integration")
        or spec.get("continuation")
        or meta.get("replicates")
        or meta.get("combine")
        or role == "worker"
        and meta.get("expected_output") != "implementation"
    ):
        return
    policy = spec["live"]
    project = campaign.get("github_project") or {}
    scope = fingerprint(
        [
            campaign["name"],
            campaign["repository"],
            campaign.get("run_subject"),
            [project.get(k) for k in ("id", "owner", "installation")],
            spec["framework"],
            role,
            request["model"],
            request["effort"],
            sorted(packet["paths"]),
            sorted(meta.get("targets", [])),
            policy.get("image"),
            {
                k: v
                for k, v in policy.items()
                if k not in ("objective", "guidance", "base", "reserve", "timeout")
            },
            spec["environment"]["epoch"],
            packet["instruction"],
        ]
    )
    packet["history"] = dict(scope=scope)
    base = packet["snapshot"]["base"]
    # A worker may follow only the exact accepted implementation on the same
    # targets. A planner may follow an unchanged base or its accepted successor.
    prior = db.execute(
        """SELECT t.receipt->>'checkpoint' AS ticket,w.operation
       FROM arc_work w JOIN arc_turn t USING(operation)
       JOIN arc_usage u ON u.campaign=w.campaign AND u.operation=w.operation::text||':'||t.role
       JOIN arc_node d ON d.operation=w.operation AND d.kind='disposition'
         AND d.metadata->>'role'=t.role AND d.status='committed'
       WHERE w.campaign=%s AND t.role=%s AND w.state='finished' AND t.state='finished'
         AND u.receipt=t.receipt AND (
           (t.role='mastermind' AND w.spec#>>'{snapshot,base}'=%s) OR EXISTS (
             SELECT FROM arc_node a JOIN arc_work child ON child.operation=a.operation
             WHERE a.campaign=w.campaign AND a.kind='acceptance' AND a.author='controller'
             AND a.body=%s AND (a.operation=w.operation OR
               (t.role='mastermind' AND child.spec->>'planner'=w.operation::text))))
       ORDER BY w.created DESC LIMIT 1""",
        (campaign["name"], role, base, base),
    ).fetchone()
    if prior and prior["ticket"]:
        packet["history"].update(parent=str(prior["operation"]), ticket=prior["ticket"])


TTL = 24 * 3600
MAX_HISTORY = 1024 * 1024


def purge(root, *, revoke=False):
    for path in root.glob("history-*.json"):
        try:
            if revoke or time.time() - path.stat().st_mtime > TTL:
                path.unlink(missing_ok=True)
        except FileNotFoundError:
            pass


class History:
    def __init__(self, spec, account, home, args):
        from .mcp.registry import contract

        self.root = session.PROFILE.parent / "turns"
        purge(self.root)
        self.home = Path(home)
        self.spec = spec
        self.request = spec["packet"]["history"]
        self.identity = fingerprint(
            [self.request["scope"], account, spec["role"], contract(), args]
        )
        self.parent = None

    def restore(self):
        ticket = self.request.get("ticket", "")
        if not re.fullmatch("[0-9a-f]{64}", ticket):
            return
        file = self.root / f"history-{ticket}.json"
        try:
            data = json.loads(file.read_bytes())
        except (FileNotFoundError, ValueError, RecursionError):
            return
        if (
            fingerprint(data) != ticket
            or data["identity"] != self.identity
            or data["operation"] != self.request["parent"]
            or data["expiry"] < time.time()
            or data["last_input"] >= self.spec["packet"].get("turn_reserve", 2**63)
        ):
            return
        # Claim before dispatch. Concurrent siblings get isolated fresh threads.
        try:
            file.unlink()
        except FileNotFoundError:
            return
        session.sync_directory(self.root)
        relative = Path(data.pop("relative"))
        if (
            relative.is_absolute()
            or ".." in relative.parts
            or relative.parts[0] != "sessions"
        ):
            raise ValueError("invalid session location")
        path = self.home / relative
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_text(data.pop("history"))
        self.parent = data
        return data, path

    def journal(self, server):
        if self.parent and server.previous != self.parent["total"]:
            raise ValueError("inconsistent usage baseline")
        # The operation intent already excludes replay after a lost terminal.
        session.save(
            self.root
            / (self.spec["operation"] + "-" + self.spec["role"] + ".baseline"),
            dict(
                binding=fingerprint(self.spec),
                thread=server.thread,
                previous=server.previous,
                parent=self.parent,
                identity=self.identity,
            ),
        )

    def checkpoint(self, server, reply):
        if reply["state"] != "finished":
            return
        if any("contextCompaction" in s["actions"] for s in server.steps):
            return
        paths = list(self.home.glob("sessions/**/rollout-*.jsonl"))
        if (
            len(paths) != 1
            or paths[0].is_symlink()
            or paths[0].stat().st_size > MAX_HISTORY
        ):
            return
        path = paths[0]
        # App Server can flush the terminal event just after turn/completed.
        for _ in range(20):
            history = path.read_text()
            if history.endswith("\n"):
                tail = json.loads(history.splitlines()[-1])["payload"]
                if (
                    tail.get("type") == "task_complete"
                    and tail.get("turn_id") == reply["turn"]
                ):
                    break
            time.sleep(0.025)
        else:
            return
        packet = self.spec["packet"]
        seen = {
            str(n["id"]): fingerprint(n)
            for n in packet.get("context", {}).get("nodes", [])
        }
        data = dict(
            last_input=server.steps[-1]["usage"]["input_tokens"],
            seen=seen,
            base=packet.get("snapshot", {}).get("base"),
            identity=self.identity,
            operation=self.spec["operation"],
            total=server.previous,
            thread=server.thread,
            turn=reply["turn"],
            model=server.model,
            relative=str(path.relative_to(self.home)),
            history=history,
            expiry=int(time.time()) + TTL,
        )
        ticket = fingerprint(data)
        session.save(self.root / f"history-{ticket}.json", data)
        return ticket
