"""Fetch only public pinned artifacts into an operator-chosen private directory."""

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
from urllib.request import urlopen

MANIFEST = "ae8ba9b80ee181b6c10f8199870e5fca984f187d8ffa7880ab9cb728957a93a3"
ARCHIVE = "9d1d13cc16437a2748e1cc7af7e98cc31a5dea23a9cd82705f374abf49d7b084"
RELEASE = "https://github.com/ollaya-dev/ollaya/releases/download/v0.18.0/ollaya-linux-amd64.tar.zst"
SOURCE = "https://raw.githubusercontent.com/ollaya-dev/ollaya/8f400d45c5ee9bcf55a628b21993d3022ab34b89/registry/v2/library/decima/manifests/small"


def fetch(path, url, digest, size):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        tmp = path.with_suffix(".partial")
        with urlopen(url, timeout=90) as response, tmp.open("wb") as out:
            while data := response.read(1 << 20):
                out.write(data)
                if out.tell() > size:
                    raise ValueError("asset size exceeded")
        if hashfile(tmp) != digest:
            raise ValueError("asset digest mismatch")
        tmp.replace(path)
    if hashfile(path) != digest:
        raise ValueError("stored asset digest mismatch")


def hashfile(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main(root):
    manifest = root / "models/manifests/ollaya.dev/library/decima/small"
    fetch(manifest, SOURCE, MANIFEST, 65536)
    spec = json.loads(manifest.read_bytes())
    for layer in [spec["config"], *spec["layers"]]:
        pin = layer["digest"].split(":")[1]
        fetch(
            root / "models/blobs" / ("sha256-" + pin),
            layer["urls"][0],
            pin,
            layer["size"],
        )
    fetch(root / "runtime.tar.zst", RELEASE, ARCHIVE, 23520204)
    print("model layers and release verified")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
