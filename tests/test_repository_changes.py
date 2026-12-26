import hashlib
import json
import os
import runpy
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

from arc_lab.controller.repository import BRANCH, Repository, validate_changes

STAMP = "2026-01-01T12:00:00+00:00"
SCOPE = ["lookup.txt", "src/"]
BASE = {"lookup.txt": "linear\n", "src/scan.txt": "scan\n"}
DELTA = {"lookup.txt": "indexed\n", "src/scan.txt": None, "src/index.txt": "index\n"}
GRADE = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "runner/native/grade-example.py")
)["grade"]


def encode(request):
    return json.dumps(request, sort_keys=True, separators=(",", ":")).encode()


class RepositoryChanges(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.remote = Path(temp, "product")
        self.remote.mkdir()
        self.git("init", "-q", "-b", "main")
        (self.remote / "src").mkdir()
        for path, content in {
            **BASE,
            "protected": "sealed",
            "src-other": "private",
        }.items():
            (self.remote / path).write_text(content)
        (self.remote / "link").symlink_to("protected")
        self.git("add", ".")
        self.git(
            "-c", "user.name=T", "-c", "user.email=t@localhost", "commit", "-qm", "base"
        )
        self.base = self.git("rev-parse", "HEAD")
        self.git("branch", "arc/research")
        self.repo = self.open_repo()

    def git(self, *args):
        return (
            subprocess.check_output(["git", "-C", self.remote, *args]).decode().strip()
        )

    def open_repo(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        return Repository(
            root, str(self.remote), dict(PATH=os.environ["PATH"], HOME=root)
        )

    def test_historical_read_does_not_move_campaign_or_expose_other_files(self):
        from contextlib import nullcontext
        from unittest.mock import patch

        from arc_lab.controller import repository_tools as tools
        from arc_lab.controller.mcp import registry

        self.git("config", "uploadpack.allowFilter", "true")
        self.git(
            "-c",
            "user.name=T",
            "-c",
            "user.email=t@example.invalid",
            "tag",
            "-a",
            "before",
            "-m",
            "pinned",
        )
        (self.remote / "lookup.txt").write_text("new answer")
        self.git("add", ".")
        self.git(
            "-c",
            "user.name=T",
            "-c",
            "user.email=t@example.invalid",
            "commit",
            "-qm",
            "advance",
        )
        current = self.git("rev-parse", "HEAD")
        repo = self.open_repo()
        tools.pin_tree(repo, current, 20)
        view = tools.View(
            current,
            tools.inventory(repo, current),
            tools.history(repo, current, 20),
            repo,
        )
        args = dict(path="lookup.txt", revision=self.base[:7])
        for role in ("chat", "chat_knowledge", "mastermind", "worker", "analist"):
            self.assertFalse(registry.check(role, "repository.read", args))
            self.assertFalse(registry.check(role, "repository.refs", {}))
        refs = view.query("repository.refs", {})["entries"]
        self.assertIn(dict(ref="refs/tags/before", commit=self.base), refs)
        with tools.grant("op", view):
            for revision in (
                self.base,
                self.base[:7],
                "arc/research",
                "refs/tags/before",
            ):
                old = tools.chat_read(
                    "op",
                    current,
                    "repository.read",
                    dict(args, revision=revision, limit=3),
                )
                self.assertEqual((old["text"], old["revision"]), ("lin", self.base))
                rest = view.query(
                    "repository.read",
                    dict(args, revision=old["revision"], offset=old["next_offset"]),
                )
                self.assertEqual(rest["text"], "ear\n")
            self.assertEqual(
                view.query("repository.read", dict(path="lookup.txt"))["text"],
                "new answer",
            )
            self.assertIn(
                "error", tools.chat_read("op", self.base, "repository.read", args)
            )
            for invalid in (
                "HEAD~1",
                "--upload-pack=x",
                "refs/heads/main:lookup.txt",
                "../x",
            ):
                self.assertIn(
                    "error", view.query("repository.read", dict(args, revision=invalid))
                )
            self.assertIn(
                "error", view.query("repository.read", dict(args, path="link"))
            )
            self.assertIn(
                "lookup.txt",
                view.query("repository.list", dict(revision="before"))["entries"],
            )
            self.assertIn(
                "lookup.txt",
                view.query(
                    "repository.search", dict(revision="before", query="lookup")
                )["entries"],
            )
        self.assertIn("error", tools.chat_read("op", current, "repository.read", args))
        turn = dict(
            campaign="demo",
            spec=dict(
                live=dict(repository="demo/test"),
                snapshot=dict(
                    base=current,
                    files={"lookup.txt": "new answer"},
                    commits=view.commits,
                ),
            ),
        )
        with patch.object(
            tools.repository,
            "open_repository",
            return_value=nullcontext(self.open_repo()),
        ):
            page = tools.research_read(turn, "repository.read", args)
        self.assertEqual(page["revision"], self.base)
        self.assertEqual(page["text"], "linear\n")
        self.assertEqual(self.git("rev-parse", "HEAD"), current)

    def test_development_context_is_pinned_and_not_editable(self):
        from arc_lab.controller import repository_tools, live

        for name, content in {"Cargo.toml": "[workspace]", "Cargo.lock": "version = 4",
                              "src/code.rs": "fn main() {}", "protected.rs": "hidden",
                              "test.txt": "api_key=hidden"}.items():
            (self.remote / name).write_text(content)
        self.git("add", ".")
        self.git("-c", "user.name=T", "-c", "user.email=t@localhost", "commit", "-qm", "source")
        pin = self.git("rev-parse", "HEAD")
        self.git("branch", "-f", "arc/research", pin)
        snap = self.repo.snapshot(pin, ["lookup.txt"])
        context = repository_tools.development_files(self.repo, snap)
        self.assertEqual(set(context), {"Cargo.toml","Cargo.lock","src/code.rs","src/scan.txt"})
        spec = dict(snapshot=dict(snap, development=context), operation="sample", context={},
                    live=dict(paths=["lookup.txt"], objective="test", model="demo",
                              reserve=10, effort="low"))
        for role in ("worker", "mastermind"):
            packet = live.packet(spec, role)["packet"]
            self.assertIn("Cargo.toml", packet["snapshot"]["files"])
            self.assertEqual(packet["paths"], ["lookup.txt"])
        self.assertEqual(set(snap["files"]), {"lookup.txt"})
        with self.assertRaises(ValueError):
            validate_changes(snap["files"], {"src/code.rs": "edit"}, ["lookup.txt"])

    def test_automatic_large_project(self):
        from contextlib import nullcontext
        from unittest.mock import Mock, patch
        from arc_lab.controller import live, checks, control, repository_tools

        db = Mock()
        db.execute.return_value.fetchone.return_value = dict(scope=dict(entries=52561))
        self.assertIsNone(
            control.setup_issue(db, dict(discovery_status="complete", name="demo"))
        )
        self.git("config", "uploadpack.allowFilter", "true")
        self.git("config", "uploadpack.allowAnySHA1InWant", "true")

        def stdin(*args, data):
            return (
                subprocess.check_output(["git", "-C", self.remote, *args], input=data)
                .decode()
                .strip()
            )

        blob = stdin("hash-object", "-w", "--stdin", data=b"x" * (9 << 20))
        small = self.git("rev-parse", "HEAD:lookup.txt")
        tree = stdin(
            "mktree",
            data=(
                f"100644 blob {blob}\tlarge.txt\n"
                + "".join(f"100644 blob {small}\tn{i}.txt\n" for i in range(52561))
            ).encode(),
        )
        base = stdin(
            "-c",
            "user.name=T",
            "-c",
            "user.email=t@localhost",
            "commit-tree",
            tree,
            "-m",
            "large",
            data=b"",
        )
        for branch in ("refs/heads/main", BRANCH):
            self.git("update-ref", branch, base)
        repo = self.repo
        repo.remote = self.remote.as_uri()
        repo.initial_base = base
        checked = ["n0.txt", "result.json"]
        snap = repo.snapshot(base, ["**"], checked=checked)
        self.assertEqual(snap["files"], {"n0.txt": "linear\n"})
        snap["checked"] = checked
        spec = dict(
            snapshot=snap,
            plan=dict(
                metadata=dict(targets=["n52560.txt", "../escape", "private/secret.txt"])
            ),
        )
        other = self.open_repo()
        other.remote = repo.remote
        other.initial_base = base
        with patch.object(live, "open_repository", return_value=nullcontext(other)):
            live.task_workspace(
                spec, dict(name="demo", repository="org/repo", github_project={}), []
            )
        self.assertEqual(set(spec["task_paths"]), set(checked + ["n52560.txt"]))
        self.assertEqual(set(spec["snapshot"]["files"]), {"n0.txt", "n52560.txt"})
        reader = self.open_repo()
        reader.remote = repo.remote
        spec["live"] = dict(portable=True, repository_id="77", repository="org/demo")
        turn = dict(campaign="demo", github_project=dict(id="77"), spec=spec)
        with patch.object(repository_tools.repository, "open_repository", return_value=nullcontext(reader)):
            found = repository_tools.research_read(turn, "repository.read", dict(path="n44.txt"))
            self.assertEqual(found["text"], "linear\n")
            registered = dict(turn, github_project=None, spec=dict(
                spec, live=dict(repository="org/demo")))
            found = repository_tools.research_read(registered, "repository.read", dict(path="n44.txt"))
            self.assertEqual(found["text"], "linear\n")
        self.assertNotIn("n44.txt", spec["snapshot"]["files"])
        changes = {"result.json": "ok", "n52560.txt": "new"}
        result = checks.grade(
            dict(
                operation="test",
                files=spec["snapshot"]["files"],
                paths=spec["task_paths"],
                changes=changes,
                criteria=dict(
                    checks=[dict(test="equals", path="result.json", value="ok")]
                ),
            )
        )
        self.assertEqual(result["verdict"], "passed")
        with self.assertRaises(ValueError):
            validate_changes(
                spec["snapshot"]["files"], {"n1.txt": "unexpected"}, spec["task_paths"]
            )
        commit = repo.commit_changes(base, changes, "op", STAMP)
        repo.publish(base, commit)
        self.assertEqual(self.git("show", "arc/research:result.json"), "ok")
        self.assertEqual(self.git("rev-parse", "main"), base)
        self.assertEqual(
            repo.git("rev-parse", commit + ":large.txt").decode().strip(), blob
        )
        self.assertIn(
            b"?" + blob.encode(),
            repo.git("rev-list", "--objects", "--missing=print", base),
        )

    def test_scoped_partial_clone_and_publish(self):
        self.git("config", "uploadpack.allowFilter", "true")
        self.git("config", "uploadpack.allowAnySHA1InWant", "true")
        repo = self.repo
        repo.remote = self.remote.as_uri()
        repo.initial_base = self.base
        self.assertEqual(
            repo.snapshot(self.base, ["lookup.txt"])["files"],
            {"lookup.txt": "linear\n"},
        )
        commit = repo.commit_changes(self.base, {"lookup.txt": "changed"}, "op", STAMP)
        repo.publish(self.base, commit)
        self.assertEqual(self.git("show", "arc/research:lookup.txt"), "changed")
        self.assertEqual(self.git("show", "arc/research:protected"), "sealed")
        self.assertEqual(self.git("show", "main:lookup.txt"), "linear")

    def test_project_text_scope(self):
        (self.remote / ".arc").mkdir()
        (self.remote / ".arc/check").write_text("protected")
        (self.remote / "data").write_bytes(b"\0binary")
        self.git("add", ".")
        self.git("-c", "user.name=T", "-c", "user.email=t@localhost", "commit", "-qm", "files")
        head = self.git("rev-parse", "HEAD")
        self.git("branch", "-f", "arc/research", head)
        view = self.repo.snapshot(head, ["**"])
        self.assertIn("lookup.txt", view["files"])
        self.assertIn("src/scan.txt", view["files"])
        for name in ("data", ".arc/check", "link"):
            self.assertNotIn(name, view["files"])
        self.assertEqual(validate_changes({}, {"src/new": "new"}, ["**"]), {"src/new": "new"})
        for path in (".github/workflows/test.yml", ".arc/check", "../outside", "lib/.git/config"):
            with self.assertRaises(ValueError):
                validate_changes({}, {path: "bad"}, ["**"])

    def test_first_publication_preserves_default_branch(self):
        self.git("branch", "-D", "arc/research")
        self.git("branch", "-m", "trunk")
        self.repo.initial_base = self.base
        view = self.repo.snapshot(self.base, SCOPE)
        self.assertEqual(view["main"], self.base)
        candidate = self.repo.commit_changes(self.base, DELTA, "op", STAMP)
        self.assertEqual(self.repo.publish(self.base, candidate), candidate)
        self.assertEqual(self.git("rev-parse", "trunk"), self.base)
        self.assertEqual(self.git("rev-parse", "arc/research"), candidate)

    def test_personal_clean_fast_forward(self):
        self.git("branch","-D","arc/research")
        self.repo.initial_base = self.base
        def advance(path):
            (self.remote/path).write_text("new")
            self.git("add",".")
            self.git("-c","user.name=T","-c","user.email=t@example.invalid","commit","-qm","advance")
            return self.git("rev-parse","HEAD")
        tip = advance("new.txt")
        self.assertEqual(self.repo.initial_tip(self.base),tip)
        self.assertEqual(self.repo.snapshot(tip,["**"])["base"],tip)
        (self.remote/".arc").mkdir()
        advance(".arc/evaluator")
        with self.assertRaises(ValueError):
            self.repo.initial_tip(tip)

    def test_empty_start_and_first_publication(self):
        from arc_lab.controller.repository import EMPTY_BASE
        from provisioner.publication import Approval, publish_accepted
        from provisioner.github import Repository as Target

        remote = self.enterContext(tempfile.TemporaryDirectory())
        subprocess.run(["git", "init", "--bare", "-q", "-b", "main", remote], check=True)

        def fresh():
            root = self.enterContext(tempfile.TemporaryDirectory())
            return Repository(root, remote, dict(PATH=os.environ["PATH"], HOME=root), empty_start=True)

        repo = fresh()
        self.assertEqual(repo.snapshot(EMPTY_BASE, SCOPE)["files"], {})
        commit = fresh().commit_changes(EMPTY_BASE, BASE, "op", STAMP)
        self.assertEqual(repo.git("ls-remote", remote), b"")
        approval = Approval("uid", Target(1,2,3,"user/test"), "test", "op",
                            STAMP, tuple(SCOPE), EMPTY_BASE, commit, EMPTY_BASE)
        self.assertEqual(publish_accepted(fresh(), approval, BASE, lambda: approval), commit)
        self.assertEqual(fresh().snapshot(commit, SCOPE)["files"], BASE)
        self.assertEqual(repo.git("ls-remote", remote, "refs/heads/main"), b"")
        with self.assertRaises(ValueError):
            repo.snapshot(EMPTY_BASE, SCOPE)

    def test_reviewed_personal_publication(self):
        from provisioner.publication import Approval, publish_accepted
        from provisioner.github import Repository as Target
        from unittest.mock import Mock

        commit = self.repo.commit_changes(self.base, DELTA, "op", STAMP)
        approval = Approval("uid", Target(1,2,3,"user/test"), "test", "op",
                            STAMP, tuple(SCOPE), self.base, commit)
        with self.assertRaises(PermissionError):
            publish_accepted(self.open_repo(), approval, {"lookup.txt":"tampered"}, lambda: approval)
        with self.assertRaises(PermissionError):
            publish_accepted(self.open_repo(), approval, DELTA, Mock(side_effect=[approval, None]))
        self.assertEqual(self.git("rev-parse", BRANCH), self.base)
        for _ in range(2):
            self.assertEqual(publish_accepted(self.open_repo(), approval, DELTA, lambda: approval), commit)
        self.assertEqual(self.git("rev-parse", "main"), self.base)

    def test_upstream_poll(self):
        (self.remote / "lookup.txt").write_text("main-only\n")
        self.git(
            "-c",
            "user.name=T",
            "-c",
            "user.email=t@test",
            "commit",
            "-qam",
            "main change",
        )
        view = self.repo.snapshot(self.base, SCOPE)
        self.assertEqual(view["integrated"], self.base)
        self.assertEqual(view["changed"], ["lookup.txt"])
        self.assertFalse(view["outside_scope"])
        self.assertIn("main-only", view["upstream"])
        prev = dict(
            observed=view["main"],
            reviewed=view["main"],
            integrated=self.base,
            action="defer",
        )
        (self.remote / ".arc").mkdir()
        (self.remote / ".arc" / "project.py").write_text("private marker")
        self.git("add", ".arc")
        self.git(
            "-c",
            "user.name=T",
            "-c",
            "user.email=t@test",
            "commit",
            "-qm",
            "package change",
        )
        view = self.repo.snapshot(self.base, SCOPE, prev)
        self.assertTrue(view["outside_scope"] and view["package_changed"])
        review = self.repo.package_review(self.base)
        self.assertEqual(review["paths"], [".arc/project.py"])
        self.assertEqual(review["relation"], "behind")
        self.assertEqual(self.repo.package_review(view["main"])["total"], 0)
        self.assertNotIn("private marker", str(view))
        self.assertEqual(view["reviewed"], prev["observed"])
        self.git("update-ref", "refs/heads/main", self.base)
        review = self.repo.package_review(view["main"])
        self.assertEqual(review["relation"], "ahead")
        self.assertEqual(review["paths"], [])
        with self.assertRaises((ValueError, subprocess.CalledProcessError)):
            self.repo.snapshot(self.base, SCOPE, prev)

    def test_independent_grade_and_reconstruct(self):
        snap = self.repo.snapshot(self.base, SCOPE)
        self.assertEqual(snap["files"], BASE)
        request = encode(
            dict(
                operation="op",
                role="grade",
                package="a" * 40,
                base=self.base,
                files=snap["files"],
                changes=DELTA,
                paths=SCOPE,
                criteria={},
            )
        )
        result = GRADE(request)
        self.assertEqual(result["binding"], hashlib.sha256(request).hexdigest())
        self.assertEqual(result["verdict"], "passed")
        tree = validate_changes(snap["files"], DELTA, SCOPE)
        self.assertEqual(snap["files"], BASE)
        commit = self.repo.commit_changes(self.base, DELTA, "op", STAMP)
        retry = self.open_repo()
        self.assertEqual(
            commit,
            retry.commit_changes(
                self.base, dict(reversed(list(DELTA.items()))), "op", STAMP
            ),
        )
        self.assertEqual(
            retry.git("rev-parse", commit + "^").decode().strip(), self.base
        )
        self.assertEqual(retry.git("show", commit + ":protected"), b"sealed")
        self.assertEqual(self.git("rev-parse", BRANCH), self.base)
        self.assertEqual(retry.publish(self.base, commit), commit)
        self.assertEqual(self.repo.snapshot(commit, SCOPE)["files"], tree)
        self.assertEqual(self.git("rev-parse", "main"), self.base)
        with self.assertRaises(ValueError):
            self.repo.snapshot(self.base, SCOPE)

    def test_legacy_commit_and_new_directory(self):
        commit = self.repo.commit(self.base, "lookup.txt", "indexed\n", "op", STAMP)
        self.assertEqual(self.repo.git("show", commit + ":lookup.txt"), b"indexed\n")
        changes = {"new/deep/file": "α\n", "src/empty": ""}
        self.assertEqual(validate_changes({}, changes, ["new/", "src/"]), changes)
        second = self.repo.commit_changes(self.base, changes, "op2", STAMP)
        self.assertEqual(self.repo.git("show", second + ":lookup.txt"), b"linear\n")
        self.assertEqual(
            self.repo.git("show", second + ":new/deep/file"), "α\n".encode()
        )

    def test_upstream_directory_cannot_expand_reviewed_file(self):
        path = self.remote / "lookup.txt"
        path.unlink()
        path.mkdir()
        (path / "private").write_text("outside the scope")
        self.git("add", ".")
        self.git(
            "-c", "user.name=T", "-c", "user.email=t@localhost", "commit", "-qm", "move"
        )
        with self.assertRaises(ValueError):
            self.repo.snapshot(self.base, ["lookup.txt"])

    def test_recursive_scope_fails_closed(self):
        self.git("switch", "-q", "arc/research")
        for kind in ("link", "binary", "hidden", "executable"):
            with self.subTest(kind=kind):
                path = self.remote / "src" / (".hidden" if kind == "hidden" else kind)
                if kind == "link":
                    path.symlink_to("../protected")
                else:
                    path.write_bytes(b"text" if kind != "binary" else b"x\0y")
                    if kind == "executable":
                        path.chmod(0o755)
                self.git("add", ".")
                self.git(
                    "-c",
                    "user.name=T",
                    "-c",
                    "user.email=t@localhost",
                    "commit",
                    "-qm",
                    kind,
                )
                tip = self.git("rev-parse", "HEAD")
                with self.assertRaises(ValueError):
                    self.repo.snapshot(tip, ["src/"])
                path.unlink()

    def test_invalid_git_paths(self):
        for path in ("link", "link/", "src", "link/new", "protected/new", ".arc/"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.repo.snapshot(self.base, [path])
        for changes in (
            {},
            {"link": "x"},
            {"link/new": "x"},
            {"src": "replace directory"},
            {"protected/new": "x"},
            {"missing": None},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.repo.commit_changes(self.base, changes, "op", STAMP)


class Validation(unittest.TestCase):
    def test_scope(self):
        self.assertEqual(validate_changes(BASE, {}, SCOPE), BASE)
        for path in (
            "src",
            "src-other/x",
            "lookup.txt/b",
            "src/../x",
            "src/.git/x",
            "src//x",
            "/src/x",
            "src/a\x00",
            "src/a\\b",
            "src/*",
            "src/.arc/project.py",
        ):
            with self.subTest(path=path), self.assertRaises(ValueError):
                validate_changes(BASE, {path: "x"}, SCOPE)
        for delta in (
            {"src/a": None},
            {"src/a": False},
            {"src/a": "a\0b"},
            {"src/a": "a", "src/a/b": "b"},
        ):
            with self.subTest(delta=delta), self.assertRaises(ValueError):
                validate_changes(BASE, delta, SCOPE)
        with self.assertRaises(ValueError):
            validate_changes({"protected": "secret"}, {"protected": None}, SCOPE)

    def test_sealed_evaluator(self):
        req = dict(
            operation="op",
            role="grade",
            package="a" * 40,
            base="b" * 40,
            files={"lookup.txt": "linear\n"},
            changes={"lookup.txt": "indexed\n"},
            paths=["lookup.txt"],
            criteria={},
        )
        self.assertEqual(GRADE(encode(req))["verdict"], "passed")
        self.assertEqual(GRADE(zlib.compress(encode(req))), GRADE(encode(req)))
        with self.assertRaises(ValueError):
            GRADE(zlib.compress(encode(req)) + b"trailing")
        self.assertEqual(GRADE(encode(dict(req, changes={})))["verdict"], "failed")
        for modified in (
            dict(role="worker"),
            dict(files={"lookup.txt": "indexed\n"}),
            dict(criteria={"pass": True}),
            dict(paths=["lookup.txt", "other"]),
            dict(changes={**req["changes"], ".arc/project.py": "pass"}),
            dict(patch={"find": "x"}),
        ):
            with self.subTest(modified=modified), self.assertRaises(ValueError):
                GRADE(encode({**req, **modified}))
        with self.assertRaises(ValueError):
            GRADE(b'{"role":"worker",' + encode(req)[1:])
