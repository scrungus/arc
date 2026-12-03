"""Validate bytes from a trusted, stopped-workspace collector against the registered base."""
from hashlib import sha256

from .source_edits import MAX_SOURCE, Rejected


def candidate(path, base, expected_sha256, collected):
    if len(base) > MAX_SOURCE or sha256(base).hexdigest() != expected_sha256:
        raise Rejected("invalid_base")
    if not 0 < len(collected) <= MAX_SOURCE or b"\0" in collected:
        raise Rejected("invalid_content")
    if base == collected:
        raise Rejected("unchanged")
    try:
        source = collected.decode("utf-8")
    except UnicodeDecodeError:
        raise Rejected("invalid_utf8") from None
    return dict(path=path, base_sha256=expected_sha256, source=source)
