"""Read-only, revision-bound exploration. Never execute repository code."""

from contextlib import contextmanager
import re
import subprocess
import threading
import time

from . import repository
from .storage import encode

# Same exclusions for inventory, reads, search and discovery. Only regular Git
# blobs are addressable. No caller-provided Git expressions or filesystem paths.
EXCLUDE = re.compile(
    r"(?:^|[/_. -])(private|secrets?|credentials?|holdout|protected|hidden|datasets?|fixtures?|tokens?|keys?|answers?|vendor|node_modules|dist|build)(?:[/_. -]|$)",
    re.I,
)
TEXT = re.compile(
    r".+\.(md|rst|txt|py|go|rs|ts|tsx|js|jsx|java|c|h|cpp|cc|cu|sh|svelte|sql|toml|yaml|yml|json|r|jl|scala|css|html|swift|kt|rb|tex)$|(?:.*/)?(?:README|LICENSE|Makefile|Dockerfile|Cargo\.lock|go\.mod|go\.sum)",
    re.I,
)
SENSITIVE = re.compile(
    r"PRIVATE KEY|(?:api[_-]?key|password|access_token|authorization|client_secret)[\"']?\s*[:=]|gh[pousr]_[A-Za-z0-9]{20}|github_pat_|-----BEGIN .*KEY",
    re.I,
)
MAX_TEXT = 192000
# Paged browsing is separate from prompt assembly and editable workspaces.
MAX_BROWSE_TEXT = 2 << 20
MAX_CACHE_BYTES = 8 << 20
_LOCK = threading.Lock()
_ACTIVE = {}


def eligible(path):
    if path in (".arc/project.py", ".arc/project.json"):
        return True
    return (
        len(path) <= 240
        and TEXT.fullmatch(path)
        and not EXCLUDE.search(path)
        and all(part and not part.startswith(".") for part in path.split("/"))
        and all(ch.isprintable() and ch not in "\\:" for ch in path)
    )


def safe(text, limit=MAX_TEXT):
    return (
        len(text.encode()) <= limit
        and "\x00" not in text
        and not SENSITIVE.search(text)
    )


def pin_tree(repo, pin, depth=1):
    if not re.fullmatch("[0-9a-f]{40}", pin):
        raise ValueError("Invalid revision")
    if getattr(repo, "_tool_origin", None) is not True:
        # A clean upstream fast-forward already set up a partial origin.
        if repo.partial is not True:
            repo.git("remote", "add", "origin", repo.remote)
        repo._tool_origin = True
    repo.git(
        "fetch", "--no-tags", f"--depth={depth}", "--filter=blob:none", "origin", pin
    )


def inventory(repo, pin):
    files = {}
    listing = repo.git("ls-tree", "-rz", pin)
    repo.tree_entries = listing.count(b"\0")
    for entry in listing.split(b"\0"):
        if not entry:
            continue
        meta, raw = entry.split(b"\t", 1)
        mode, kind, oid = meta.split()
        try:
            path = raw.decode()
        except UnicodeError:
            continue
        if mode in (b"100644", b"100755") and kind == b"blob" and eligible(path):
            files[path] = oid.decode()
    return files


def history(repo, pin, count):
    if not count:
        return []
    rows = repo.git(
        "log", "--first-parent", f"--max-count={count}", "--format=%H%x09%s", pin
    )
    result = []
    for line in rows.decode(errors="replace").splitlines():
        key, sep, subject = line.partition("\t")
        if sep and re.fullmatch("[0-9a-f]{40}", key) and safe(subject):
            result.append(dict(commit=key, subject=subject[:280]))
    return result


def transient(error):
    return any(
        marker in (error.stderr or b"")
        for marker in (
            b"403",
            b"502",
            b"503",
            b"504",
            b"early EOF",
            b"connection reset",
        )
    )


def fetch_blobs(repo, oids):
    if not oids:
        return
    if not all(re.fullmatch("[0-9a-f]{40}", key) for key in oids):
        raise ValueError("Invalid tree")
    repo.git(
        "fetch",
        "--no-tags",
        "--no-write-fetch-head",
        "--filter=blob:none",
        "--stdin",
        "origin",
        data="".join(key + "\n" for key in sorted(set(oids))).encode(),
    )


def page(rows, start, limit=48):
    batch = []
    for row in rows[start : start + limit]:
        if len(encode(batch + [row])) > 6000:
            break
        batch.append(row)
    end = start + len(batch)
    return dict(
        entries=batch, next_offset=end if end < len(rows) else None, total=len(rows)
    )


class View:
    def __init__(self, pin, files, commits, repo=None):
        self.pin, self.files, self.commits, self.repo = pin, files, commits, repo
        self.cache = {}
        self.cache_bytes = 0
        self.refs = None
        self.alternate = None
        self.lock = threading.Lock()

    def texts(self, paths):
        if self.repo:
            missing = [p for p in paths if p not in self.cache]
            if missing:
                self.repo.deadline = min(
                    getattr(self, "until", float("inf")), time.monotonic() + 7
                )
                ids = [self.files[p] for p in missing]
                try:
                    fetch_blobs(self.repo, ids)
                except subprocess.CalledProcessError as exc:
                    if not transient(exc) or time.monotonic() + 2 >= self.repo.deadline:
                        raise
                    fetch_blobs(self.repo, ids)
        for p in paths:
            if not self.repo:
                text = self.files[p]
                if safe(text, MAX_BROWSE_TEXT):
                    yield p, text
                continue
            if p not in self.cache:
                # Validate the entire blob before returning even its first page.
                # A credential later in the file must block every offset.
                oid = self.files[p]
                size = int(self.repo.git("cat-file", "-s", oid))
                text = None
                if size <= MAX_BROWSE_TEXT:
                    try:
                        raw = self.repo.git("cat-file", "blob", oid).decode()
                        if safe(raw, MAX_BROWSE_TEXT):
                            text = raw
                    except UnicodeError:
                        pass
                cost = size if text is not None else 0
                while self.cache_bytes + cost > MAX_CACHE_BYTES:
                    _, previous = self.cache.pop(next(iter(self.cache)))
                    self.cache_bytes -= previous
                self.cache[p] = (text, cost)
                self.cache_bytes += cost
            text, _ = self.cache[p]
            if text is not None:
                yield p, text

    def references(self):
        # Resolve names as data. Only verified object IDs reach Git commands.
        if self.refs is None:
            refs = {}
            output = self.repo.git(
                "ls-remote", self.repo.remote, "refs/heads/*", "refs/tags/*"
            )
            for line in output.decode(errors="replace").splitlines():
                oid, _, ref = line.partition("\t")
                if not (
                    re.fullmatch("[a-f0-9]{40}", oid)
                    and ref.startswith(("refs/heads/", "refs/tags/"))
                    and len(ref) <= 300
                    and safe(ref)
                ):
                    continue
                # An annotated tag advertises both its object and peeled target.
                if ref.endswith("^{}"):
                    refs[ref[:-3]] = oid
                else:
                    refs.setdefault(ref, oid)
            self.refs = refs
        return self.refs

    def resolve(self, revision):
        if re.fullmatch("[0-9a-fA-F]{40}", revision):
            return revision.lower()
        if re.fullmatch("[0-9a-fA-F]{7,39}", revision):
            matches = {
                oid
                for oid in [self.pin, *(c["commit"] for c in self.commits)]
                if oid.startswith(revision.lower())
            }
        else:
            names = (
                {revision}
                if revision.startswith("refs/")
                else {"refs/heads/" + revision, "refs/tags/" + revision}
            )
            matches = {oid for ref, oid in self.references().items() if ref in names}
        return matches.pop() if len(matches) == 1 else None

    def query(self, name, a):
        with self.lock:
            view = self
            if name == "repository.refs" or "revision" in a:
                if not self.repo:
                    return {"error": "Revision selection needs a connected repository."}
                self.repo.deadline = min(
                    getattr(self, "until", float("inf")), time.monotonic() + 7
                )
                if name == "repository.refs":
                    refs = [
                        dict(ref=ref, commit=oid)
                        for ref, oid in sorted(self.references().items())
                    ]
                    return dict(revision=self.pin, **page(refs, a.get("offset", 0)))
                pin = self.resolve(a["revision"])
                if not pin:
                    return {
                        "error": "Unknown or ambiguous revision. Use a full commit SHA or exact ref from repository.refs."
                    }
                if pin != self.pin:
                    if self.alternate is None or self.alternate.pin != pin:
                        # Fetch through the existing authenticated remote. Never
                        # check out code, change the default view or resolve a Git expression.
                        pin_tree(self.repo, pin, 20)
                        if self.repo.git("cat-file", "-t", pin).strip() != b"commit":
                            return {"error": "Expected a commit."}
                        self.alternate = View(
                            pin,
                            inventory(self.repo, pin),
                            history(self.repo, pin, 20),
                            self.repo,
                        )
                    view = self.alternate
                    if hasattr(self, "until"):
                        view.until = self.until
            return dict(revision=view.pin, **view._query(name, a))

    def _query(self, name, a):
        start = a.get("offset", 0)
        if name == "repository.history":
            return page(self.commits, start, 15)
        path = a.get("path", "").rstrip("/")
        if name == "repository.read":
            if path not in self.files:
                return {
                    "error": "No readable file at this path. List its directory first."
                }
            text = next(self.texts([path]), (None, None))[1]
            if text is None:
                return {"error": "File is protected, binary or too large."}
            part = text[start : start + a.get("limit", 5000)]
            return dict(
                path=path,
                text=part,
                line=text.count("\n", 0, start) + 1,
                next_offset=(
                    start + len(part) if start + len(part) < len(text) else None
                ),
            )
        prefix = path + "/" if path else ""
        paths = sorted(p for p in self.files if p.startswith(prefix) or p == path)
        if name == "repository.list":
            entries = set()
            for p in paths:
                child, slash, _ = p[len(prefix) :].partition("/")
                if child:
                    entries.add(prefix + child + slash)
            return page(sorted(entries), start)
        if name != "repository.search":
            raise ValueError("unknown repository tool")
        term = a["query"].casefold()
        if not a.get("content"):
            return page([p for p in paths if term in p.casefold()], start)
        # A page is a deterministic range, never a relevance cutoff.
        selected = paths[start : start + 12]
        hits = []
        for p, text in self.texts(selected):
            for i, line in enumerate(text.splitlines(), 1):
                at = line.casefold().find(term)
                if at >= 0:
                    hits.append(
                        dict(path=p, line=i, text=line[max(0, at - 90) : at + 180])
                    )
                    break
        end = start + len(selected)
        return dict(
            entries=hits,
            total=len(paths),
            scanned=len(selected),
            next_offset=end if end < len(paths) else None,
        )


@contextmanager
def grant(request, view):
    with _LOCK:
        _ACTIVE[request] = view
    try:
        yield
    finally:
        with _LOCK:
            _ACTIVE.pop(request, None)
        with view.lock:
            pass


def chat_read(request, pin, name, args):
    with _LOCK:
        view = _ACTIVE.get(request)
    if not view or view.pin != pin:
        return {"error": "Repository turn expired."}
    try:
        return view.query(name, args)
    except (ValueError, OSError, subprocess.SubprocessError):
        return {
            "error": "Could not read that page. Retry this read or narrow the directory."
        }


def research_read(turn, name, args):
    spec = turn["spec"]
    snap = spec["snapshot"]
    policy = spec.get("live", {})
    project = turn.get("github_project")
    files = spec.get("workspace", snap["files"])
    browse = (
        snap["base"] != repository.EMPTY_BASE
        and (
            name in ("repository.list", "repository.search")
            or name == "repository.read"
            and args.get("path") not in files
        )
    )
    if args.get("full", browse) or "revision" in args or name == "repository.refs":
        if (
            not policy.get("repository") or not turn.get("campaign")
            or (project and project["id"] != policy.get("repository_id"))
            or (not project and policy.get("repository_id"))
            or snap["base"] == repository.EMPTY_BASE
        ):
            return {"error": "Only the approved workspace is available."}
        try:
            with repository.open_repository(
                turn["campaign"], policy["repository"], project
            ) as git:
                git.deadline = time.monotonic() + 8
                pin_tree(git, snap["base"])
                view = View(
                    snap["base"],
                    inventory(git, snap["base"]),
                    snap.get("commits", []),
                    git,
                )
                view.until = git.deadline
                return view.query(name, args)
        except (ValueError, OSError, subprocess.SubprocessError):
            return {"error": "Repository page unavailable. Retry or narrow the path."}
    return View(
        snap["base"],
        {p: v for p, v in files.items() if eligible(p)},
        snap.get("commits", []),
    ).query(name, args)


def development_files(repo, snap):
    """Select bounded read context from the same Git tree, outside the edit grant."""
    base = snap["base"]
    if base == repository.EMPTY_BASE:
        return {}
    blobs = inventory(repo, base)
    parents = {p.rpartition("/")[0] for p in snap["files"]}
    manifests = {"Cargo.toml", "Cargo.lock", "go.mod", "go.sum", "pyproject.toml",
                 "requirements.txt", "package.json", "package-lock.json", "tsconfig.json", "Makefile"}
    selected = []
    for path in blobs.keys() - snap["files"].keys():
        try:
            repository._path(path)
        except ValueError:
            continue
        parent, _, name = path.rpartition("/")
        rank = (0 if path in manifests else 1 if name in manifests else
                2 if parent in parents else 3 if path.startswith(("src/", "lib/")) else
                4 if path.startswith(("tests/", "test/")) else 5)
        selected.append((rank, path.count("/"), path))
    paths = [p for _, _, p in sorted(selected)[:96]]
    if repo.partial:
        fetch_blobs(repo, [blobs[p] for p in paths])
    remaining = 2 << 20
    context = {}
    for path in paths:
        oid = blobs[path]
        if int(repo.git("cat-file", "-s", oid)) > min(MAX_TEXT, remaining):
            continue
        try:
            content = repo.git("cat-file", "blob", oid).decode()
        except UnicodeError:
            continue
        if safe(content):
            context[path] = content
            remaining -= len(content.encode())
    return context
