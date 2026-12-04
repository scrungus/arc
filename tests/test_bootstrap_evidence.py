import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from arc_lab import bootstrap, worker_environment as env
from campaigns.jev import environment_review as review


class ReviewCLI(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base=Path(self.tmp.name)
        self.store=self.base/"accepted"
        campaign=self.store/"synthetic"
        campaign.mkdir(parents=True)
        (campaign/"progress.sqlite").touch()
        with sqlite3.connect(self.base/"codex-campaign.sqlite3") as db:
            db.executescript("CREATE TABLE campaign_scope(singleton,campaign_id); INSERT INTO campaign_scope VALUES(1,'synthetic'); CREATE TABLE accepted_source_store(singleton,directory)")
            db.execute("INSERT INTO accepted_source_store VALUES(1,?)",(str(self.store),))
        self.prior,self.revision=review.accepted_arity.profiles()
        with review.connect(self.base,self.store) as db:
            env.initialize(db,self.prior)
            self.offer=review.offer(db)
            self.proposal=review.propose(db,self.offer,"test")["proposal"]

    def runcli(self,action,*flags):
        args=["review",str(self.base),str(self.store),action,"--proposal",self.proposal,
              "--reason","test","--release","a"*40,*flags]
        out=StringIO()
        with patch.object(sys,"argv",args),redirect_stdout(out):
            review.main()
        return json.loads(out.getvalue())

    def test_refusal_persisted_visible_and_no_blind_retry(self):
        def blocked(revision,release,progress):
            progress.append("image_setup")
            raise subprocess.CalledProcessError(1,"fixture",stderr="private marker: bwrap: Operation not permitted")
        with patch.object(review,"smoke",side_effect=blocked) as probe:
            report=self.runcli("preflight")
            self.assertEqual((report["first_missing"],report["reason"]),("worker_start","namespace_denied"))
            self.assertNotIn("private marker",json.dumps(report))
            self.assertEqual(self.runcli("list")[0]["bootstrap"],report)
            with self.assertRaises(ValueError): self.runcli("approve")
            with self.assertRaisesRegex(ValueError,"already attempted"): self.runcli("preflight")
            self.assertEqual(probe.call_count,1)

    def test_startup_only_rejected(self):
        def startup(revision,release,progress):
            progress.extend(bootstrap.STAGES[:2])
            return {"synthetic":True}
        with patch.object(review,"smoke",side_effect=startup):
            self.assertEqual(self.runcli("preflight")["first_missing"],"scoped_edit")
            with self.assertRaises(ValueError): self.runcli("approve")

    def test_private_required_cannot_be_dropped_on_approval(self):
        def completed(revision,release,progress):
            progress.extend(bootstrap.STAGES)
            return {"synthetic":True}
        with patch.object(review,"smoke",side_effect=completed):
            result=self.runcli("preflight","--require","private_input")
            self.assertEqual(result["first_missing"],"private_input")
            with self.assertRaises(ValueError): self.runcli("approve")
        with review.connect(self.base,self.store) as db:
            self.assertEqual(review.active(db),self.prior)

    def test_operator_promotes_proven_synthetic_scope_only(self):
        def completed(revision,release,progress):
            progress.extend(bootstrap.STAGES)
            return {"synthetic":True}
        with patch.object(review,"smoke",side_effect=completed) as probe:
            result=self.runcli("preflight")
            self.assertEqual(result["untested"],list(bootstrap.OPTIONAL))
            self.assertEqual(self.runcli("approve")["active"],self.revision)
            self.assertEqual(probe.call_count,1)


class Diagnostics(unittest.TestCase):
    def test_only_allowlisted_transitions(self):
        for text,reason in (("ImagePullBackOff: private","image_unavailable"),
                            ("AGENTS.md: bwrap: operation not permitted","instructions_namespace_denied"),
                            ("apply_patch bwrap: permission denied","edit_namespace_denied"),
                            ("private unrelated failure",None)):
            self.assertEqual(bootstrap.stderr_category(text),reason)
