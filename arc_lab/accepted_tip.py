"""Controller-owned campaign Git store. Workers receive plain tracked files only."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile


class AcceptedTip:
    """One private bare repository and SQLite journal per operator-approved campaign."""

    ref = "refs/arc/accepted"

    def __init__(self, directory, source, start):
        if not re.fullmatch("[0-9a-f]{40}", start):
            raise ValueError("full pinned commit required")
        self.root = Path(directory)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.repo = self.root / "objects.git"
        with self.lock():
            if not self.repo.exists():
                subprocess.run(["git", "clone", "--bare", "--no-local", "--no-tags",
                                "--", str(source), str(self.repo)], check=True, capture_output=True)
            self.db = sqlite3.connect(self.root / "progress.sqlite")
            self.db.row_factory = sqlite3.Row
            with self.db:
                self.db.execute("CREATE TABLE IF NOT EXISTS origin (pin TEXT PRIMARY KEY)")
                self.db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, base TEXT NOT NULL, policy TEXT NOT NULL,
                    state TEXT NOT NULL, parent TEXT, candidate TEXT, patch TEXT,
                    receipt TEXT, resolves TEXT)""")
                self.db.execute("""CREATE TABLE IF NOT EXISTS original_grades (
                    job TEXT PRIMARY KEY, candidate TEXT NOT NULL, passed INTEGER, receipt TEXT)""")
                row = self.db.execute("SELECT pin FROM origin").fetchone()
                if row and row[0] != start:
                    raise ValueError("campaign origin mismatch")
                if not row:
                    self.git("cat-file", "-e", start + "^{commit}")
                    self.git("update-ref", self.ref, start, "0"*40)
                    self.db.execute("INSERT INTO origin VALUES (?)", (start,))

    @contextmanager
    def lock(self):
        with (self.root / "controller.lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def git(self, *args, data=None):
        return subprocess.run(["git", "--git-dir", str(self.repo), *args], input=data,
                              check=True, capture_output=True, timeout=30).stdout

    def tip(self):
        return self.git("rev-parse", self.ref).decode().strip()

    def job(self, job):
        row = self.db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
        if row is None:
            raise ValueError("unregistered job")
        entry = dict(row)
        proof = self.db.execute("SELECT candidate,passed,receipt FROM original_grades WHERE job=?", (job,)).fetchone()
        if proof:
            entry["original_grade"] = dict(proof)
        return entry

    def reconcile(self):
        for row in self.db.execute("SELECT * FROM jobs WHERE state='publishing'").fetchall():
            if self.tip() == row["parent"]:
                self.git("update-ref", self.ref, row["candidate"], row["parent"])
            if self.tip() != row["candidate"]:
                raise ValueError("accepted ref diverged from publication journal")
            with self.db:
                self.db.execute("UPDATE jobs SET state='accepted' WHERE id=?", (row["id"],))

    def admit(self, job, paths, evaluator, resolves=None):
        """Called only after controller admission. The policy and base are immutable."""
        if not paths or not re.fullmatch("[a-f0-9]{64}", evaluator):
            raise ValueError("pinned policy required")
        policy = json.dumps([sorted(set(paths)), evaluator])
        with self.lock():
            self.reconcile()
            if resolves:
                conflict = self.job(resolves)
                if conflict["state"] != "conflict" or conflict["policy"] != policy:
                    raise ValueError("resolution requires a matching conflict policy")
                previous = self.db.execute("""
                    SELECT id FROM jobs WHERE resolves=? AND id!=?
                    AND state NOT IN ('rejected','unlaunched') LIMIT 1""",(resolves,job)).fetchone()
                if previous:
                    raise ValueError("conflict already has a resolution job")
            with self.db:
                self.db.execute("INSERT OR IGNORE INTO jobs(id,base,policy,state,resolves) VALUES(?,?,?,'admitted',?)",
                                (job, self.tip(), policy, resolves))
            entry = self.job(job)
            if (entry["policy"], entry["resolves"]) != (policy, resolves):
                raise ValueError("job binding changed")
            return entry

    def files(self, commit):
        files = {}
        for item in self.git("ls-tree", "-rz", commit).split(b"\0"):
            if not item:
                continue
            meta, name = item.split(b"\t", 1)
            mode, kind, oid = meta.split()
            path = name.decode()
            if mode not in (b"100644", b"100755") or kind != b"blob" or any(
                part.lower() in ("", ".", "..", ".git") for part in path.split("/")
            ):
                raise ValueError("unsupported snapshot entry")
            files[path] = (mode.decode(), oid.decode())
        return files

    def checkout(self, job, destination):
        """Materialize the admitted Git tree into a new private worker staging directory."""
        files = self.files(self.job(job)["base"])
        if len(files) > 512:
            raise ValueError("snapshot exceeds file limit")
        total = 0
        for _, oid in files.values():
            total += int(self.git("cat-file", "-s", oid))
            if total > 8 * 1024 * 1024:
                raise ValueError("snapshot exceeds byte limit")
        destination = Path(destination)
        destination.mkdir(mode=0o700, exist_ok=False)
        for name, (mode, oid) in files.items():
            path = destination / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as out:
                out.write(self.git("cat-file", "blob", oid))
            path.chmod(0o700 if mode == "100755" else 0o600)

    def candidate_commit(self,parent,objects):
        tree = self.git("rev-parse", parent+"^{tree}").decode().strip()
        def replace(tree, prefix, changes):
            entries = self.git("ls-tree", "-z", tree).split(b"\0")[:-1]
            result = []
            for line in entries:
                meta, name = line.split(b"\t", 1)
                mode, kind, oid = meta.decode().split()
                path = prefix + name.decode()
                if path in changes:
                    oid = changes[path]
                elif kind == "tree" and any(p.startswith(path+"/") for p in changes):
                    oid = replace(oid, path+"/", changes)
                result.append(f"{mode} {kind} {oid}\t".encode()+name+b"\0")
            return self.git("mktree", "-z", data=b"".join(result)).decode().strip()
        tree = replace(tree, "", objects)
        candidate = self.git("-c","user.name=ARC","-c","user.email=arc@localhost",
                             "commit-tree",tree,"-p",parent,"-m","ARC campaign candidate").decode().strip()
        return candidate

    def finish(self, job, edits, grade):
        """Trusted collector supplies changed regular-file bytes. grade runs outside worker."""
        with self.lock():
            self.reconcile()
            entry = self.job(job)
            paths, evaluator = json.loads(entry["policy"])
            if not edits or set(edits) - set(paths) or sum(map(len, edits.values())) > 262144:
                raise ValueError("edit scope or size")
            base = self.files(entry["base"])
            parent = self.tip()
            current = self.files(parent)
            objects = {}
            for path, content in sorted(edits.items()):
                if path not in base or type(content) != bytes or b"\0" in content:
                    raise ValueError("unsupported edit")
                oid = self.git("hash-object", "-w", "--stdin", data=content).decode().strip()
                if oid == base[path][1]:
                    raise ValueError("unchanged edit")
                objects[path] = oid
            patch = json.dumps(objects, sort_keys=True)
            if entry["state"] != "admitted":
                if entry["patch"] != patch:
                    raise ValueError("artifact replay mismatch")
                if entry["state"] != "base_passed":
                    return entry
            # Keep the original worker blobs reachable, including conflict inputs.
            anchor = hashlib.sha256(job.encode()).hexdigest()
            for path, oid in objects.items():
                key = hashlib.sha256(path.encode()).hexdigest()
                self.git("update-ref", f"refs/arc/artifacts/{anchor}/{key}", oid)
            for path, oid in list(objects.items()):
                if current.get(path) == base[path]:
                    continue
                conflict = path not in current or current[path][0] != base[path][0]
                if not conflict:
                    with tempfile.TemporaryDirectory(dir=self.root) as tmp:
                        inputs = []
                        for label, blob in zip(("current", "base", "worker"),
                                               (current[path][1], base[path][1], oid)):
                            dest = Path(tmp) / label
                            dest.write_bytes(self.git("cat-file", "blob", blob))
                            inputs.append(str(dest))
                        merged = subprocess.run(["git", "merge-file", "-p", *inputs],
                                                capture_output=True, timeout=30)
                        if merged.returncode < 0 or merged.returncode > 127:
                            raise RuntimeError("merge failed")
                        conflict = merged.returncode != 0
                        if not conflict:
                            objects[path] = self.git("hash-object", "-w", "--stdin",
                                                     data=merged.stdout).decode().strip()
                if conflict:
                    with self.db:
                        self.db.execute("UPDATE jobs SET state='conflict',parent=?,patch=? WHERE id=?",
                                        (parent, patch, job))
                    return self.job(job)
            if parent != entry["base"] and entry["state"] != "base_passed":
                original = self.candidate_commit(entry["base"],json.loads(patch))
                self.git("update-ref","refs/arc/originals/"+anchor,original)
                with self.db:
                    self.db.execute("INSERT INTO original_grades(job,candidate) VALUES(?,?)",(job,original))
                    self.db.execute("UPDATE jobs SET state='grading_base',patch=? WHERE id=?",(patch,job))
                passed, receipt = grade(original,evaluator)
                if type(passed) is not bool or not re.fullmatch("[0-9a-f]{64}", receipt):
                    raise ValueError("invalid original grade receipt")
                with self.db:
                    self.db.execute("UPDATE original_grades SET passed=?,receipt=? WHERE job=?",(int(passed),receipt,job))
                    self.db.execute("UPDATE jobs SET state=?,parent=?,candidate=?,receipt=? WHERE id=?",
                                    ("base_passed" if passed else "rejected", entry["base"],original,receipt,job))
                if not passed:
                    return self.job(job)
            candidate = self.candidate_commit(parent, objects)
            # Keep candidate reachable even on rejection or process death during grading.
            anchor = hashlib.sha256(job.encode()).hexdigest()
            self.git("update-ref", "refs/arc/candidates/"+anchor, candidate)
            with self.db:
                self.db.execute("UPDATE jobs SET state='grading',parent=?,candidate=?,patch=? WHERE id=?",
                                (parent,candidate,patch,job))
            verdict, receipt = grade(candidate, evaluator)
            if type(verdict) != bool or not re.fullmatch("[0-9a-f]{64}", receipt):
                raise ValueError("invalid grade receipt")
            with self.db:
                self.db.execute("UPDATE jobs SET state=?,receipt=? WHERE id=?",
                                ("publishing" if verdict else "rejected",receipt,job))
            self.reconcile()
            return self.job(job)
