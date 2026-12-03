"""Operator-only acquisition. Run in a private, empty artifact directory."""

import csv
import hashlib
import io
import json
from pathlib import Path
from urllib.request import urlopen

MODEL = "cross-encoder/ms-marco-TinyBERT-L2-v2"
MODEL_REV = "81d1926f67cb8eee2c2be17ca9f793c7c3bd20cc"
CORPUS_REV = "b3b5335604bf5ee3c4447671af975ea25143d4f5"
LABEL_REV = "2938d17dc3b09882fdb8c12bbbe2e2dc0e75a029"
registry = {}


def acquire(repo, revision, path, local):
    dataset = repo.startswith("datasets/")
    api = "datasets/" + repo[9:] if dataset else "models/" + repo
    folder = path.rpartition("/")[0]
    meta = json.load(
        urlopen(
            f"https://huggingface.co/api/{api}/tree/{revision}/{folder}", timeout=30
        )
    )
    item = next(v for v in meta if v["path"] == path)
    if item["size"] > 32 * 1024**2:
        raise ValueError("asset exceeds per-file cap")
    data = urlopen(
        f"https://huggingface.co/{repo}/resolve/{revision}/{path}", timeout=60
    ).read(item["size"] + 1)
    sha = hashlib.sha256(data).hexdigest()
    if len(data) != item["size"]:
        raise ValueError("incomplete asset")
    if "lfs" in item:
        if sha != item["lfs"]["oid"]:
            raise ValueError("LFS checksum mismatch")
    elif (
        hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
        != item["oid"]
    ):
        raise ValueError("Git checksum mismatch")
    Path(local).write_bytes(data)
    registry[local] = {
        "repo": repo,
        "revision": revision,
        "path": path,
        "sha256": sha,
        "bytes": len(data),
    }


def main():
    import duckdb
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    acquire(MODEL, MODEL_REV, "onnx/model.onnx", "model.onnx")
    acquire(MODEL, MODEL_REV, "tokenizer.json", "tokenizer.json")
    for kind in ["queries", "corpus"]:
        acquire(
            "datasets/BeIR/scifact",
            CORPUS_REV,
            f"{kind}/{kind}-00000-of-00001.parquet",
            kind + ".parquet",
        )
    acquire("datasets/BeIR/scifact-qrels", LABEL_REV, "train.tsv", "train.tsv")
    Path("sources.json").write_text(json.dumps(registry, sort_keys=True))
    labels = list(csv.DictReader(Path("train.tsv").open(), delimiter="\t"))
    # First 8 numerically ordered development query IDs with a judged document.
    pairs = sorted(
        {
            (int(r["query-id"]), int(r["corpus-id"]))
            for r in labels
            if int(r["score"]) > 0
        }
    )
    gold = {}
    for q, d in pairs:
        gold.setdefault(q, d)
    queries = dict(
        duckdb.sql("select cast(_id as bigint),text from 'queries.parquet'").fetchall()
    )
    corpus = dict(
        duckdb.sql(
            "select cast(_id as bigint),title || ' ' || text from 'corpus.parquet'"
        ).fetchall()
    )
    tok = Tokenizer.from_file("tokenizer.json")
    sess = ort.InferenceSession("model.onnx", providers=["CPUExecutionProvider"])
    items = []
    for q, d in list(gold.items())[:8]:
        token_count = len(tok.encode(queries[q], corpus[d]).ids)
        tok.enable_truncation(max_length=64)
        tok.enable_padding(length=64, pad_id=0, pad_token="[PAD]")
        enc = tok.encode(queries[q], corpus[d])
        tok.no_truncation()
        tok.no_padding()
        fields = {
            "input_ids": enc.ids,
            "attention_mask": enc.attention_mask,
            "token_type_ids": enc.type_ids,
        }
        expected = float(
            sess.run(
                None,
                {
                    i.name: np.array([fields[i.name]], dtype=np.int64)
                    for i in sess.get_inputs()
                },
            )[0].flat[0]
        )
        items.append(
            {
                "query": q,
                "document": d,
                "tokens": token_count,
                "fields": fields,
                "cpu_logit": expected,
            }
        )
    assert len(items) == 8
    Path("pairs.json").write_text(json.dumps(items, allow_nan=False))
    print(
        "verified and prepared",
        len(items),
        "labeled pairs",
        sum(x["bytes"] for x in registry.values()),
        "source bytes",
    )


if __name__ == "__main__":
    main()
