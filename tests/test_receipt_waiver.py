import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4
from arc_lab import token_usage as t
from arc_lab.bounded_loop import encode, digest


class ReceiptWaiver(unittest.TestCase):
    def test_operator_transition(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp)
            db=sqlite3.connect(base/"codex-campaign.sqlite3")
            scope,_=t.campaign_scope(db,100)
            op=str(uuid4())
            self.assertTrue(t.reserve(db,op,100))
            def journal(name,events):
                folder=base/name
                folder.mkdir()
                path=folder/"loop.db"
                with sqlite3.connect(path) as log:
                    log.execute("CREATE TABLE loop_events(id INTEGER PRIMARY KEY,kind,payload,sha)")
                    for kind,payload in events:
                        blob=encode(payload)
                        log.execute("INSERT INTO loop_events VALUES(NULL,?,?,?)",(kind,blob,digest(blob)))
                return path,digest(blob)
            prior,pin=journal("prior",[("finished",dict(campaign_id=scope))])
            db.execute("INSERT INTO campaign_reports VALUES(?)",(pin,))
            db.commit()
            broken,_=journal("broken",[("start",dict(campaign_id=scope,commission=dict(prior_report_sha256=pin))),("planner_reserved",dict(operation=op))])
            cmd=[sys.executable,"-m","campaigns.jev.waive_receipt",str(base),str(broken),str(prior)]
            def apply(*args):
                return subprocess.run(cmd+list(args),capture_output=True,text=True)
            self.assertEqual(json.loads(apply().stdout)["operation"],op)
            with self.assertRaises(RuntimeError): t.reserve(db,"blocked",100)
            args=["--confirm-terminated","--reason","fixture interruption","--additional-measured-tokens","10","--campaign",scope,"--operation",op]
            for idx in (-1,-3):
                wrong=args.copy()
                wrong[idx]="*"
                self.assertNotEqual(apply(*wrong).returncode,0)
            for _ in range(2):
                result=apply(*args)
                self.assertEqual(result.returncode,0,result.stderr)
                state=json.loads(result.stdout)["accounting"]
                self.assertEqual(state["unknown_attempts"],1)
                self.assertEqual(state["blocking_unknown_attempts"],0)
                self.assertIsNone(state["guaranteed_headroom"])
            from campaigns.jev.waive_receipt import allows_replacement
            self.assertTrue(allows_replacement(db,broken,prior))
            self.assertFalse(allows_replacement(db,prior,prior))
            self.assertTrue(t.reserve(db,"next",100))
            with self.assertRaises(RuntimeError): t.reserve(db,"later",100)
            for _ in range(2):
                t.observe(db,"next","two",dict(input_tokens=7,output_tokens=3))
            self.assertFalse(t.reserve(db,"over",100))
            for _ in range(2):
                t.observe(db,op,"one",dict(input_tokens=3,output_tokens=1))
            state=t.summary(db)
            self.assertEqual((state["known_tokens"],state["unknown_attempts"],state["waiver_history"]),(14,0,[op]))
            self.assertFalse(t.reserve(db,"over",100))
            db.close()
