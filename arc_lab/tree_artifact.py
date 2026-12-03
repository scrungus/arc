"""Validate a bounded tar inventory from the stopped, read-only worker volume."""
import io
from pathlib import Path
import sys
import tarfile


def inspect(raw):
    if len(raw) > 12 * 1024 * 1024:
        raise ValueError("archive size")
    result = {}
    total = 0
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        for index, member in enumerate(archive):
            if index >= 1024:
                raise ValueError("entry count")
            name = member.name
            if name == "." and member.isdir():
                continue
            name = name.removeprefix("./")
            if any(part.lower() in ("", ".", "..", ".git") for part in name.split("/")):
                raise ValueError("invalid path")
            if name in result or member.mode & 0o7000:
                raise ValueError("duplicate or special mode")
            if member.isdir():
                result[name] = None
            elif member.isreg() and not member.sparse:
                total += member.size
                if total > 8 * 1024 * 1024:
                    raise ValueError("tree size")
                result[name] = (bool(member.mode & 0o111), archive.extractfile(member).read())
            else:
                raise ValueError("special file")
    return result


def collect(before, after, path):
    base, candidate = inspect(before), inspect(after)
    if set(base) != set(candidate) or any(base[k] != candidate[k] for k in base if k != path):
        raise ValueError("outside registered path")
    if candidate[path] is None or candidate[path][0] != base[path][0]:
        raise ValueError("changed file type or mode")
    return candidate[path][1]


if __name__ == "__main__":
    before, after, path = sys.argv[1:]
    sys.stdout.buffer.write(collect(Path(before).read_bytes(), Path(after).read_bytes(), path))
