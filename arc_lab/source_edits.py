"""A bounded text-only codec for a registered single-file replacement contract."""
import hashlib


MAX_SOURCE = 32768
MAX_ENVELOPE = 16384
PREFIX = "Return JSON with path,base_sha256,source (complete replacement for "


class Rejected(ValueError):
    pass


def enabled(context):
    path = context.get("path")
    return (isinstance(path, str) and isinstance(context.get("source"), str)
            and isinstance(context.get("instructions"), str)
            and context["instructions"].startswith(f"{PREFIX}{path})."))


def packet(context):
    source = context["source"].encode()
    if len(source) > MAX_SOURCE or hashlib.sha256(source).hexdigest() != context["base_sha256"]:
        raise ValueError("invalid registered source snapshot")
    instructions = context["instructions"].split(").", 1)[1]
    return dict(context, instructions=(
        "Return a JSON object with result containing either path and edits or only reason (a nonempty explanation up to 4096 UTF-8 bytes). Each edit has old and new strings. "
        "Use 1 to 8 disjoint exact anchors, each unique in the original source. Include only changed "
        "regions and enough surrounding text to identify each location. No prose or full-file echo. "
        "The controller applies these edits to this pinned source and runs the registered evaluator. "
        "The final JSON must fit 16384 UTF-8 bytes. " + instructions))


def apply(context, answer):
    if not isinstance(answer, dict) or set(answer) != {"path", "edits"}:
        raise Rejected("wrong_fields")
    if answer["path"] != context["path"]:
        raise Rejected("outside_path")
    edits = answer["edits"]
    if not isinstance(edits, list) or not 1 <= len(edits) <= 8:
        raise Rejected("edit_count")
    source = context["source"]
    spans = []
    for edit in edits:
        if not isinstance(edit, dict) or set(edit) != {"old", "new"} or not all(isinstance(v,str) for v in edit.values()):
            raise Rejected("wrong_fields")
        old,new = edit["old"],edit["new"]
        if not old or old == new:
            raise Rejected("unchanged")
        offset = source.find(old)
        if offset < 0 or source.find(old,offset+1) >= 0:
            raise Rejected("nonunique_or_missing_anchor")
        spans.append((offset,offset+len(old),new))
    end = 0
    chunks = []
    for left,right,new in sorted(spans):
        if left < end:
            raise Rejected("overlapping_edits")
        chunks.extend((source[end:left],new))
        end = right
    result = "".join([*chunks,source[end:]])
    if result == source:
        raise Rejected("unchanged")
    try:
        size = len(result.encode())
    except UnicodeEncodeError:
        raise Rejected("invalid_utf8") from None
    if not 1 <= size <= MAX_SOURCE:
        raise Rejected("source_size")
    return dict(path=context["path"],base_sha256=context["base_sha256"],source=result)
