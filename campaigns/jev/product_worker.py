"""Fixed Jev CLI acceptance profile. Worker proposes one Rust argument guard."""
import difflib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile
import uuid

REV = "6f940196f8ac5a14dbe9046d19c414fcd7ba6d51"
PATH = "src/main.rs"
IMAGE = "docker.io/library/rust@sha256:45c1c35cd364b8055e9e86f8ecd3e8c874b2dcb658d8a4f94b5d111aa0d651a2"
VENDOR = "1b4e54607f63a12e691b39f461171e4977dcfdafded52b544d1c1331c64f7c91"
ANCHOR = "fn main()->Result<()>{\n"
GUARD = re.compile(r'if std::env::args\(\)\.(?:count|len)\(\) (?:!=|>|<|==) [0-9] \{ return Err\("[A-Za-z0-9 :._-]{1,96}"\.into\(\)\); \}')
CHECK = """
set -eu
cd /tmp
tar -xf -
cd src
export HOME=/tmp CARGO_HOME=/tmp/cargo
cargo --config 'source.crates-io.replace-with="vendor"' --config 'source.vendor.directory="/tmp/vendor"' build --offline --locked -q
cargo --config 'source.crates-io.replace-with="vendor"' --config 'source.vendor.directory="/tmp/vendor"' test --offline --locked -q >&2
q='{"op":"stats","scope":"fixture"}'
printf '%s' "$q" | target/debug/jev-engine valid.db | grep -Fx '{"documents":0,"relations":0}' >/dev/null
if printf '%s' "$q" | target/debug/jev-engine >/dev/null 2>&1; then exit 2; fi
if printf '%s' "$q" | target/debug/jev-engine extra.db surplus >/dev/null 2>&1; then echo surplus_accepted
elif test ! -e extra.db; then echo surplus_rejected_before_open
else exit 3; fi
"""


def sha(data):
    return hashlib.sha256(data).hexdigest()


def sources():
    repo = Path(os.environ["ARC_JEV_PRODUCT_REPO"]).resolve(strict=True)
    raw = subprocess.check_output(["git", "-C", repo, "archive", "--format=tar", REV], timeout=10)
    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
        return {m.name: archive.extractfile(m).read() for m in archive if m.isfile()}


def packet(prediction):
    source = sources()[PATH]
    return dict(task="Add a Rust argument-count guard as the first statement of main. Require exactly one database argument before opening it.",
                expected_outcome=prediction, repository="scrungus/jev-engine", revision=REV,
                path=PATH, source=source.decode(), base_sha256=sha(source),
                guard_fullmatch=GUARD.pattern, formatting="No indentation, trailing newline, backticks or Markdown. MESSAGE contains only letters, digits, space, colon, dot, underscore or hyphen. One ASCII space at each space in the grammar. Return actual Rust quotes in the decoded string.",
                response="Return JSON with exactly path, base_sha256 and guard. Use a single line: if std::env::args().count() OP INTEGER { return Err(\"MESSAGE\".into()); }")


def vendor_files():
    root = Path(os.environ["ARC_JEV_VENDOR"]).resolve(strict=True)
    files = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError("unexpected vendor symlink")
        if path.is_file():
            data = path.read_bytes()
            if path.name == ".cargo-checksum.json":
                data = json.dumps(json.loads(data), sort_keys=True).encode()
            files[path.relative_to(root).as_posix()] = data
    digest = sha(json.dumps({k: sha(v) for k, v in files.items()}, sort_keys=True).encode())
    if digest != VENDOR:
        raise ValueError("unverified dependency tree")
    return files


def check(source, vendor, *, script=CHECK):
    engine = os.environ.get("ARC_JEV_CONTAINER", "podman")
    if engine not in ("podman", "docker"):
        raise ValueError("unregistered container runtime")
    name = "arc-jev-eval-" + uuid.uuid4().hex
    with tempfile.TemporaryFile() as stream:
        with tarfile.open(fileobj=stream, mode="w") as archive:
            for prefix, files in (("src", source), ("vendor", vendor)):
                for path, data in files.items():
                    entry = tarfile.TarInfo(prefix + "/" + path)
                    entry.size = len(data)
                    archive.addfile(entry, io.BytesIO(data))
        stream.seek(0)
        args = [engine, "run", "--name", name, "--rm", "-i", "--pull=never", "--network=none",
                "--read-only", "--user=65534:65534", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                "--pids-limit=128", "--memory=2g", "--cpus=2", "--tmpfs=/tmp:rw,exec,size=1g,mode=1777",
                IMAGE, "sh", "-ec", script]
        try:
            return subprocess.run(args, stdin=stream, capture_output=True, check=True, timeout=180).stdout.decode().strip()
        finally:
            subprocess.run([engine, "rm", "-f", name], capture_output=True, timeout=15)


def evaluate(answer, state):
    source = sources()
    old = source[PATH]
    if not isinstance(answer, dict) or set(answer) != {"path", "base_sha256", "guard"} or answer["path"] != PATH or answer["base_sha256"] != sha(old):
        raise ValueError("outside registered product source")
    guard = answer["guard"]
    if not isinstance(guard, str) or not GUARD.fullmatch(guard) or old.count(ANCHOR.encode()) != 1:
        raise ValueError("invalid Rust argument guard")
    new = old.decode().replace(ANCHOR, ANCHOR + "    " + guard + "\n")
    patch = "".join(difflib.unified_diff(old.decode().splitlines(True), new.splitlines(True),
                                         fromfile="a/" + PATH, tofile="b/" + PATH)).encode()
    with (state / "candidate.patch").open("xb") as out:
        out.write(patch)
    vendor = vendor_files()
    before = check(source, vendor)
    if before != "surplus_accepted":
        raise ValueError("registered baseline failure not reproduced")
    after = check({**source, PATH: new.encode()}, vendor)
    if after not in ("surplus_rejected_before_open", "surplus_accepted"):
        raise ValueError("invalid evaluator output")
    return dict(verdict="passed" if after == "surplus_rejected_before_open" else "failed",
                evaluator="jev-cli-arity@1", cases=3, baseline=before, candidate=after, revision=REV,
                lock_sha256=sha(source["Cargo.lock"]), tests_sha256=sha(source["src/tests.rs"]),
                patch_sha256=sha(patch), snapshot_sha256=sha(old), evaluator_sha256=sha(Path(__file__).read_bytes()))
