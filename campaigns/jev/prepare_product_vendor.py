"""One-time operator acquisition of the registered public Rust dependencies."""
import hashlib
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import tomllib
from urllib.request import urlopen

from .product_worker import sources


def prepare(destination):
    if destination.exists():
        raise ValueError("destination must be new")
    lock = tomllib.loads(sources()["Cargo.lock"].decode())
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        root = Path(tmp) / "vendor"
        root.mkdir()
        for package in lock["package"]:
            if "source" not in package:
                continue
            if package["source"] != "registry+https://github.com/rust-lang/crates.io-index":
                raise ValueError("unregistered Cargo source")
            name, version = package["name"], package["version"]
            key = f"{name}-{version}"
            with urlopen(f"https://static.crates.io/crates/{name}/{key}.crate", timeout=30) as response:
                data = response.read(16 << 20)
            if hashlib.sha256(data).hexdigest() != package["checksum"]:
                raise ValueError("archive checksum mismatch")
            with tarfile.open(fileobj=io.BytesIO(data)) as archive:
                for member in archive:
                    if not member.isfile():
                        continue
                    path = Path(member.name)
                    if path.parts[0] != key or ".." in path.parts:
                        raise ValueError("unexpected archive member")
                    output = root / path
                    output.parent.mkdir(exist_ok=True, parents=True)
                    output.write_bytes(archive.extractfile(member).read())
            crate = root / key
            hashes = {str(p.relative_to(crate)): hashlib.sha256(p.read_bytes()).hexdigest()
                      for p in sorted(crate.rglob("*")) if p.is_file()}
            (crate / ".cargo-checksum.json").write_text(json.dumps(dict(package=package["checksum"], files=hashes)))
        root.rename(destination)


if __name__ == "__main__":
    prepare(Path(sys.argv[1]))
