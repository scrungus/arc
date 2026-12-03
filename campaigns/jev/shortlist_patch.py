"""Operator-registered, synthetic candidate selection task. No host repo mount."""
import difflib
import hashlib
from pathlib import Path
import re
import sqlite3
import tempfile

SOURCE = Path(__file__).parent / "snapshots" / "shortlist.sql"
PATH = "shortlist.sql"
BASE = "5fade541beae634984084112083528b37be31cec5ba6eb7bd4a6347e1ba70b67"
# This grammar admits one read-only statement; even expressions are excluded.
QUERY = re.compile(
    r"SELECT doc_id FROM candidates ORDER BY "
    r"(?:lexical_score|doc_id) (?:ASC|DESC), (?:lexical_score|doc_id) (?:ASC|DESC) LIMIT :budget;"
)


def checksum(data):
    return hashlib.sha256(data).hexdigest()


def packet():
    data = SOURCE.read_bytes()
    if checksum(data) != BASE:
        raise ValueError("registered snapshot changed")
    return dict(task="Implement a budgeted lexical shortlist using descending lexical_score and ascending doc_id for ties. Return JSON containing only path, base_sha256 and replacement (one SQL statement).",
                snapshot="synthetic-shortlist@1", path=PATH, base_sha256=BASE,
                source=data.decode(), allowed_paths=[PATH])


def evaluate(answer, state):
    original = packet()["source"]
    if not isinstance(answer, dict) or set(answer) != {"path", "base_sha256", "replacement"}:
        raise ValueError("invalid replacement artifact")
    if answer["path"] != PATH or answer["base_sha256"] != BASE:
        raise ValueError("outside registered snapshot")
    query = answer["replacement"]
    if not isinstance(query, str) or len(query) > 192 or not QUERY.fullmatch(query.rstrip("\n")):
        raise ValueError("outside read-only query grammar")
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / PATH
        source.write_text(original)
        source.write_text(query.rstrip("\n") + "\n")
        candidate = source.read_text()
        patch = "".join(difflib.unified_diff(original.splitlines(True), candidate.splitlines(True),
                                             fromfile="a/" + PATH, tofile="b/" + PATH)).encode()
        with (state / "candidate.patch").open("xb") as out:
            out.write(patch)
        rows = [(9, 2), (1, -1), (7, 2), (2, 0)]
        expected = [i for i, score in sorted(rows, key=lambda row: (-row[1], row[0]))]
        db = sqlite3.connect(":memory:")
        try:
            db.execute("CREATE TABLE candidates(doc_id INTEGER, lexical_score INTEGER)")
            db.executemany("INSERT INTO candidates VALUES(?,?)", rows)
            db.execute("PRAGMA query_only=ON")
            passed = all([r[0] for r in db.execute(candidate, {"budget": n})] == expected[:n]
                         for n in range(6))
        finally:
            db.close()
    return dict(evaluator="synthetic-shortlist@1", cases=6, verdict="passed" if passed else "failed",
                snapshot_sha256=BASE, patch_sha256=checksum(patch),
                evaluator_sha256=checksum(Path(__file__).read_bytes()), source_sha256=checksum(candidate.encode()))
