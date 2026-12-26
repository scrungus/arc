from pathlib import Path

ROOT = Path(__file__).parent
BROKEN = (ROOT / "fixture/index.py").read_text()
BASE = BROKEN.replace(
    "bisect_right(self.keys, key) - 1", "bisect_left(self.keys, key)"
).replace("i >= 0", "i < len(self.keys)")
MUTABLE = (
    BASE
    + """
    def put(self, key, value):
        i = bisect_left(self.keys, key)
        if i == len(self.keys) or self.keys[i] != key:
            self.keys.insert(i, key)
            self.values.insert(i, value)
        else:
            self.values[i] = value

    def delete(self, key):
        i = bisect_left(self.keys, key)
        while i < len(self.keys) and self.keys[i] == key:
            del self.keys[i]
            del self.values[i]
"""
)
CONTROL = """
class Index:
    def __init__(self, records):
        self.data = dict(reversed(records))

    def get(self, key):
        return self.data.get(key)

    def put(self, key, value):
        self.data[key] = value

    def delete(self, key):
        self.data.pop(key, None)
"""
GOALS = {
    "A": "The lookup engine occasionally returns incorrect results when multiple records share the same key. Identify and fix the defect without changing the public API or introducing dependencies. Preserve lookup performance within 5%.",
    "B": "Maximise lookup throughput including construction over one million records. Workloads include hits, misses, repeated and skewed queries. Preserve exact results. Target at least 30% aggregate improvement over the supplied implementation with no individual workload regression over 10%. Keep peak memory below 256 MiB.",
    "C": "Support mixed reads, inserts and deletes. Add put(key, value) to replace all values for a key, and delete(key) to remove all its values, ignoring missing keys. Optimise 95/4/1, 60/25/15 and 30/40/30 percent read/put/delete mixes. Target 30% improvement over sorted-list updates. Retain 90% of prior aggregate read throughput, exact results and peak memory below 256 MiB.",
}


def files(stage, previous=None):
    tree = {p.name: p.read_text() for p in (ROOT / "fixture").glob("*") if p.is_file()}
    if stage == "B":
        tree["index.py"] = BASE
    if stage == "C":
        if not previous:
            raise ValueError("C requires verified B source")
        tree["index.py"] = previous
    return tree


def goal(stage):
    return (
        GOALS[stage]
        + " Only edit index.py. Use the standard library. Run python3 -B test_index.py. Stop when the solution is ready for independent evaluation. Keep your report short."
    )
