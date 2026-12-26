"""In-memory index over records sorted by integer key."""
from bisect import bisect_left, bisect_right


class Index:
    def __init__(self, records):
        self.keys = [k for k, _ in records]
        self.values = [v for _, v in records]

    def get(self, key):
        i = bisect_right(self.keys, key) - 1
        if i >= 0 and self.keys[i] == key:
            return self.values[i]
        return None
