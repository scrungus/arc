"""Fixed evaluator and bounded Rust edit grammar for Jev document fields."""
import difflib
import json
from . import product_worker as product

PATH = "src/lib.rs"
FIELDS = ("scope", "id", "text")
ANCHOR = "filter(|s| !s.is_empty())"
CHECK = product.CHECK.split("q=")[0] + """
for case in blank padded normal; do
  if target/debug/jev-engine "$case.db" < "fixture-$case.json" >/dev/null 2>&1; then
    echo "$case:accepted"
  else
    echo "$case:rejected"
  fi
done
"""


def packet(spec, prediction):
    source = product.sources()[PATH]
    return dict(task=spec["objective"], expected_outcome=prediction, field=spec["field"],
                repository=spec["repository"], revision=product.REV, path=PATH,
                base_sha256=product.sha(source), source=source.decode(), replace=ANCHOR,
                response='Return JSON with exactly path, base_sha256 and replacement. Use Rust form: filter(|s| !s.is_empty() && (k != "FIELD" || !s.METHOD().is_empty())). FIELD is the registered field; METHOD is trim, trim_start or trim_end.')


def evaluate(answer, state, spec):
    source = product.sources()
    old = source[PATH]
    field = spec["field"]
    if not isinstance(answer, dict) or set(answer) != {"path", "base_sha256", "replacement"} or answer["path"] != PATH or answer["base_sha256"] != product.sha(old):
        raise ValueError("outside registered product source")
    options = {f'filter(|s| !s.is_empty() && (k != "{field}" || !s.{method}().is_empty()))'
               for method in ("trim", "trim_start", "trim_end")}
    replacement = answer["replacement"]
    if not isinstance(replacement, str) or replacement not in options:
        raise ValueError("invalid Rust field filter")
    if old.count(ANCHOR.encode()) != 1:
        raise ValueError("registered source anchor changed")
    new = old.decode().replace(ANCHOR, replacement)
    patch = "".join(difflib.unified_diff(old.decode().splitlines(True), new.splitlines(True),
                                         fromfile="a/"+PATH, tofile="b/"+PATH)).encode()
    with (state / "candidate.patch").open("xb") as out:
        out.write(patch)
    fixtures = {}
    for case, value in (("blank", " \t "), ("padded", " ok "), ("normal", "ok")):
        request = dict(scope="fixture", op="upsert", id="doc", text="sample")
        request[field] = value
        fixtures["fixture-"+case+".json"] = json.dumps(request).encode()
    vendor = product.vendor_files()
    inputs = {**source, **fixtures}
    before = product.check(inputs, vendor, script=CHECK).splitlines()
    after = product.check({**inputs, PATH:new.encode()}, vendor, script=CHECK).splitlines()
    if before != ["blank:accepted", "padded:accepted", "normal:accepted"]:
        raise ValueError("registered baseline failure not reproduced")
    return dict(verdict="passed" if after == ["blank:rejected", *before[1:]] else "failed",
                evaluator=spec["evaluator"], cases=3, baseline=before, candidate=after,
                patch_sha256=product.sha(patch), snapshot_sha256=product.sha(old),
                evaluator_sha256=spec["evaluator_sha256"], revision=product.REV)
