"""Private per-campaign Git snapshots of declarative candidates, including losers."""

import json
from pathlib import Path
import subprocess


def checkpoint(home, c, job, plan):
    repo = Path(home) / "workspaces" / c
    repo.mkdir(parents=True, exist_ok=True)

    def git(*args, body=None):
        return subprocess.check_output(
            ["git", "-c", "core.hooksPath=/dev/null", "-C", str(repo), *args],
            input=body,
            text=True,
            stderr=subprocess.DEVNULL,
            env={
                "PATH": "/usr/bin:/bin",
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": "/dev/null",
                "GIT_AUTHOR_NAME": "ARC",
                "GIT_AUTHOR_EMAIL": "arc@localhost",
                "GIT_COMMITTER_NAME": "ARC",
                "GIT_COMMITTER_EMAIL": "arc@localhost",
                "GIT_AUTHOR_DATE": "2001-01-01T00:00:00Z",
                "GIT_COMMITTER_DATE": "2001-01-01T00:00:00Z",
            },
        ).strip()

    git("init", "--bare", "--quiet")
    blob = git(
        "hash-object", "-w", "--stdin", body=json.dumps(plan, sort_keys=True) + "\n"
    )
    tree = git("mktree", body=f"100644 blob {blob}\tplan.json\n")
    commit = git("commit-tree", tree, "-m", f"Registered experiment {job}")
    git("update-ref", "refs/heads/trial-" + job, commit)
    return commit
