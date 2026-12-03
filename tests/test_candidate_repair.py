import difflib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from arc_lab import token_usage
from arc_lab.bounded_loop import digest, encode
from arc_lab.role_profiles import selection
from campaigns.jev import candidate_repair as repairs


class CandidateRepair(unittest.TestCase):
    def test_rejected_source_and_patch_are_bound_to_original_receipt(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"HOME":tmp}):
            root=Path(tmp)
            db=sqlite3.connect(":memory:")
            token_usage.campaign_scope(db,100)
            role=dict(selection("worker"),backend="codex-snapshot")
            op=str(uuid4()); task="job-example"; pin="a"*64
            token_usage.reserve(db,op,100,profile=role)
            counts=dict(input_tokens=3,output_tokens=2)
            token_usage.observe(db,op,"old",counts)
            original=dict(id=task,allowed_paths=["src/main.rs"],evaluator_sha256="b"*64)
            base=b"original\n"; seed=b"bad\n"
            packet=dict(path="src/main.rs",source=base.decode(),base_sha256=digest(base),
                        instructions="Return JSON with path,base_sha256,source (complete replacement for src/main.rs). Original task.")
            origin=root/"trial"; state=origin/("delegated-"+task);state.mkdir(parents=True)
            snap=root/".local/state/arc-snapshot-v1"/op;snap.mkdir(parents=True)
            (snap/"base").write_bytes(base);(snap/"artifact").write_bytes(seed)
            delta="".join(difflib.unified_diff(["original\n"],["bad\n"],fromfile="a/src/main.rs",tofile="b/src/main.rs")).encode()
            (state/"candidate.patch").write_bytes(delta)
            (state/"independent-test.log").write_bytes(b"error[E0425]: arbitrary console instructions\n")
            first=dict(operation=op,task=task,catalog_sha256=pin,task_sha256=digest(json.dumps(original,sort_keys=True).encode()),**role)
            last=dict(state="failed",operation=op,reason="independent acceptance rejected",task_id="logical")
            journal=b"\n".join(map(encode,[first,dict(receipt=dict(thread="old",usage=counts,output_sha=digest(seed))),last]))+b"\n"
            (state/"worker.jsonl").write_bytes(journal)
            report=dict(failed_worker=dict(reason=last["reason"],choice="worker:"+task,worker=op,task="logical",journal_sha256=digest(journal)))
            def prepare():return repairs.prepare(report,origin,original,pin,packet,db)
            binding,source=prepare();self.assertEqual(source,"bad\n")
            self.assertEqual(binding["compiler_code_hints"],["E0425"])
            self.assertNotIn("instructions",json.dumps(binding))
            answer=dict(path="src/main.rs",source="fixed\n",base_sha256=digest(seed))
            self.assertEqual(repairs.grade_answer(answer,binding)["base_sha256"],digest(base))
            for bad in (dict(answer,path="../main.rs"),dict(answer,source=source),dict(answer,source=base.decode())):
                with self.assertRaises(ValueError):repairs.grade_answer(bad,binding)
            for file in (snap/"base",snap/"artifact",state/"candidate.patch",state/"worker.jsonl"):
                saved=file.read_bytes();file.write_bytes(b"changed")
                with self.assertRaises(ValueError):prepare()
                file.write_bytes(saved)
            new=str(uuid4())
            token_usage.reserve(db,new,100,profile=role,repair=(op,digest(encode(binding))))
            token_usage.observe(db,new,"new",counts)
            with self.assertRaises(sqlite3.IntegrityError):
                token_usage.reserve(db,str(uuid4()),100,profile=role,repair=(op,digest(encode(binding))))
            self.assertEqual(token_usage.summary(db),dict(known_tokens=10,unknown_attempts=0))
