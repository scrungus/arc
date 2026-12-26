import subprocess
import unittest
from unittest.mock import Mock, patch
from arc_lab.controller import chat_context as context
from arc_lab.controller.repository import Repository


class Context(unittest.TestCase):
    def test_empty_pin_is_a_readable_empty_tree(self):
        from arc_lab.controller import live

        pin = context.repository.EMPTY_BASE
        turn = dict(campaign="demo", github_project=dict(id=1),
                    spec=dict(snapshot=dict(base=pin, files={}),
                              live=dict(repository="org/demo", repository_id=1)))
        spec = dict(operation="demo", context={}, snapshot=dict(base=pin, files={}, checked=[]),
                    live=dict(paths=["**"], objective="test", model="demo", reserve=10, effort="low"))
        prompt = live.packet(spec, "mastermind")["packet"]["instruction"]
        self.assertIn("no committed files", prompt)
        self.assertNotIn("full=true", prompt)
        read = context.tools.research_read
        with patch.object(context.repository, "open_repository") as opened:
            for tool in ("repository.list", "repository.search"):
                result = read(turn, tool, dict(full=True, query="total"))
                self.assertEqual(result["entries"], [])
                self.assertEqual(result["revision"], pin)
            missing = read(turn, "repository.read", dict(full=True, path="result.json"))
            self.assertIn("No readable file", missing["error"])
            turn["github_project"]["id"] = 2
            self.assertIn("error", read(turn, "repository.list", dict(full=True)))
            opened.assert_not_called()

    def test_agent_picks_file_in_large_tree(self):
        revision = "a" * 40
        big = "b" * 40
        secret = "c" * 40
        match = "d" * 40
        rows = [f"100644 blob {i:040x}\tfile{i}.py" for i in range(10001)]
        rows += [
            f"100644 blob {big}\tbench/lookup.py",
            f"100644 blob {secret}\tprivate/lookup.py",
            f"100644 blob {match}\tlookup.py",
        ]

        def git(cmd, *args, data=None):
            if cmd == "log":
                return b""
            if cmd == "ls-tree":
                self.assertEqual(args, ("-rz", revision))
                return "\0".join(rows).encode()
            if cmd == "fetch":
                self.assertIn("--filter=blob:none", args)
                if data is not None:
                    self.assertIn("--stdin", args)
                    ids = data.decode().splitlines()
                    self.assertIn(match, ids)
                    self.assertNotIn(secret, ids)
                    self.assertEqual(len(ids), 1)
                return b""
            if cmd == "cat-file":
                mode, oid = args
                if mode == "-s":
                    return b"192001" if oid == big else b"10"
                self.assertNotIn(oid, (big, secret))
                return b"lookup" if oid == match else b"password=redacted"
            self.assertEqual(cmd, "remote")

        with patch.object(
            context.repository, "open_repository"
        ) as opened, patch.object(
            context.repository, "app_transport", return_value=True
        ):
            opened.return_value.__enter__.return_value.git = git
            pin, files = context.inspect(
                dict(
                    binding="test", repository="org/test", project={}, revision=revision
                ),
                "lookup",
            )
        self.assertEqual(pin, revision)
        self.assertEqual(
            files.query("repository.search", {"query": "lookup.py", "offset": 1})[
                "entries"
            ],
            ["lookup.py"],
        )

        self.assertEqual(
            files.query("repository.read", {"path": "lookup.py"})["text"], "lookup"
        )
        self.assertIn(
            "error", files.query("repository.read", {"path": "private/lookup.py"})
        )
        self.assertIsNotNone(files.query("repository.list", {})["next_offset"])

    def test_scoped_search_and_draft(self):
        from arc_lab.controller.mcp import registry

        self.assertEqual(
            {t["name"] for t in registry.catalog("chat_draft")},
            registry.REPO_READS | {"tools.search"},
        )
        view = context.tools.View(
            "a" * 40, {f"notes/{n:03d}.md": "a\nmatch" for n in range(19)}, []
        )
        one = view.query(
            "repository.search", dict(query="match", content=True, path="notes")
        )
        two = view.query(
            "repository.search",
            dict(query="match", content=True, path="notes", offset=one["next_offset"]),
        )
        self.assertEqual(len(one["entries"] + two["entries"]), 19)
        self.assertEqual(two["entries"][-1]["line"], 2)
        self.assertIsNone(two["next_offset"])
        self.assertIn(
            "error",
            context.tools.research_read(
                dict(spec=dict(snapshot=dict(base=view.pin, files={}))),
                "repository.list",
                dict(full=True),
            ),
        )

    def test_denied_read_requires_new_authorization(self):
        denied = subprocess.CalledProcessError(128, "git", stderr=b"HTTP 403")
        with patch.object(
            context, "_inspect", side_effect=[denied, ("a", [])]
        ) as read, patch.object(context.time, "sleep"):
            self.assertEqual(context.inspect({}, ""), ("a", []))
            self.assertEqual(read.call_count, 2)
            self.assertEqual(
                read.call_args_list[0].args[-1], read.call_args_list[1].args[-1]
            )

    def test_repository_refresh_retries_on_one_deadline(self):
        busy = subprocess.CalledProcessError(128, "git", stderr=b"HTTP 503")
        with patch.object(context, "_inspect", side_effect=[busy]*3 + [("pin", [])]) as read, patch.object(context.time, "sleep"):
            self.assertEqual(context.inspect({}, ""), ("pin", []))
            self.assertEqual(len({c.args[-1] for c in read.call_args_list}), 1)
        with patch.object(context, "_inspect", side_effect=busy), patch.object(
            context.time, "monotonic", side_effect=[0, 42]
        ):
            with self.assertRaises(subprocess.CalledProcessError):
                context.inspect({}, "")

    def test_error_explanations_are_distinct_and_redacted(self):
        db = Mock()
        db.execute.return_value.fetchall.return_value = []
        t = dict(id="id", repository="example", campaign=None)
        m = dict(ordinal=1, body="hi", guidance=None, parent=None, objective="")
        for failure, expected in [
            (subprocess.CalledProcessError(128, "private", stderr=b"503 private"), "refresh repository"),
            (subprocess.TimeoutExpired("private", 10), "timed out"),
            (
                subprocess.CalledProcessError(128, "private", stderr=b"403 private"),
                "verify repository",
            ),
            (
                subprocess.CalledProcessError(128, "private", stderr=b"private"),
                "campaign revision",
            ),
        ]:
            with patch.object(
                context, "inspect", side_effect=failure
            ), self.assertRaisesRegex(context.ContextError, expected) as exc:
                context.build(db, t, m)
            self.assertNotIn("private", str(exc.exception))

    def test_deadline_does_not_start_a_command(self):
        repo = Repository.__new__(Repository)
        repo.deadline = 0
        with self.assertRaises(subprocess.TimeoutExpired):
            repo.git("fetch")
