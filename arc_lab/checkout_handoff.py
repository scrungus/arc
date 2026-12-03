"""Offline checkout collector wire contract. Only a trusted collector emits frames."""
import base64
import binascii
import hashlib
import json
import re
from uuid import UUID

from . import snapshot_artifact, tree_artifact
from .bounded_loop import encode
from .source_edits import MAX_SOURCE


def checksum(raw):
    return hashlib.sha256(raw).hexdigest()


def binding(operation, revision, environment, path, source):
    if (str(UUID(operation)) != operation or not re.fullmatch("[0-9a-f]{40}", revision)
            or not re.fullmatch("[0-9a-f]{64}", environment)
            or path not in ("src/main.rs", "src/lib.rs") or len(source) > MAX_SOURCE):
        raise ValueError("unsupported checkout binding")
    return dict(operation=operation, revision=revision, environment=environment,
                path=path, base_sha256=checksum(source))


def pack(binding, before, stopped_snapshot):
    """Trusted process only, with an immutable seed and no remaining writer."""
    path = binding["path"]
    source = tree_artifact.inspect(before)[path][1]
    result = tree_artifact.collect(before, stopped_snapshot, path)
    snapshot_artifact.candidate(path, source, binding["base_sha256"], result)
    return encode(dict(version=1, binding=binding, source_b64=base64.b64encode(result).decode(),
                       sha256=checksum(result)))


def receive(raw, expected, base):
    # Do not interpret worker chatter, multiple frames, missing bytes or extra fields.
    if not isinstance(raw, bytes) or len(raw) > 48000:
        raise ValueError("collector frame size")
    def unique(pairs):
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError("duplicate collector field")
        return value
    frame = json.loads(raw, object_pairs_hook=unique)
    if (not isinstance(frame, dict) or set(frame) != {"version","binding","sha256","source_b64"}
            or type(frame["version"]) is not int or frame["version"] != 1 or frame["binding"] != expected):
        raise ValueError("collector binding mismatch")
    try:
        data = base64.b64decode(frame["source_b64"], validate=True)
    except (ValueError, TypeError, binascii.Error) as exc:
        raise ValueError("invalid collector bytes") from exc
    if frame["sha256"] != checksum(data):
        raise ValueError("collector checksum mismatch")
    return snapshot_artifact.candidate(expected["path"],base,expected["base_sha256"],data)
