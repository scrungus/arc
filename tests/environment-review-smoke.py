"""Run from a clean release checkout on the prepared rootless fixture host."""
import contextlib
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from unittest.mock import patch

from arc_lab import token_usage, worker_environment as env
from arc_lab.inference import Result,Usage
from campaigns.jev import accepted_arity, commission, environment_review as review
from campaigns.jev.fixture_inference import Fixture


class Planner(Fixture):
    def infer(self,req,record):
        if "preflight-cargo-feedback" in req.context["available"]:
            choice="preflight-cargo-feedback"
        elif review.ACTION in req.context["available"]:
            assert req.context["environment_bootstrap"]["state"]=="verified"
            choice=review.ACTION
        else:
            choice="stop"
        # Fixed offline planner for the commissioning test.
        decision=dict(choice=choice,prediction="Enable bounded compiler feedback for later workers.",
                      rationale="Fixture operator review",alternatives="stop")
        return Result(decision,Usage("fixture-"+choice,dict(input_tokens=2,output_tokens=1)),env.digest(decision))


def commission_proposal(base,directory):
    argv=["commission",str(base),str(base/"plan"),"--enable-worker-task","jev-cli-arity","--accepted-source",str(directory),
          "--offer-environment-review","--bootstrap-release",subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip(),"--worker-backend","codex-snapshot","--mastermind-backend","fixture"]
    with patch.dict(commission.BACKENDS,fixture=Planner),patch.object(commission,"brief",return_value="synthetic review"),patch.object(sys,"argv",argv),contextlib.redirect_stdout(io.StringIO()) as out:
        commission.main()
    results=json.loads(out.getvalue())["results"]
    assert [r["choice"] for r in results]==["preflight-cargo-feedback",review.ACTION]
    return results[1]["summary"]["proposal"]


def main():
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp)
        directory=base/"sources"
        with sqlite3.connect(base/"codex-campaign.sqlite3") as ledger:
            campaign,_=token_usage.campaign_scope(ledger,100)
            ledger.execute("CREATE TABLE accepted_source_store(singleton INTEGER PRIMARY KEY,directory TEXT)")
            ledger.execute("INSERT INTO accepted_source_store VALUES(1,?)",(str(directory),))
        path=directory/campaign
        path.mkdir(parents=True)
        before,after=accepted_arity.profiles()
        with sqlite3.connect(path/"progress.sqlite") as db:
            env.initialize(db,before)
            assert env.bind(db,"already-admitted")==before
            proposal=commission_proposal(base,directory)
            assert review.active(db)==before
            release=subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip()
            args=[sys.executable,"-m","campaigns.jev.environment_review",str(base),str(directory),"approve","--proposal",proposal,"--reason","verified synthetic review","--release",release]
            for suffix in (["--smoke","untrusted"],["--permissions","network"]):
                assert subprocess.run(args+suffix,capture_output=True).returncode!=0
            assert review.active(db)==before
            result=json.loads(subprocess.check_output(args,text=True))
            assert result["active"]==after
            assert env.bind(db,"already-admitted")==before and env.bind(db,"later")==after
            proof=json.loads(db.execute("SELECT proof FROM environment_smokes WHERE digest=?",(result["evidence"],)).fetchone()[0])
            assert proof["release"]==release and proof["revision"]==after
            assert subprocess.run(args,capture_output=True).returncode!=0
            stale=env.propose(db,before,after,"second request based on superseded revision")
            args[args.index(proposal)]=stale
            assert subprocess.run(args,capture_output=True).returncode!=0
            print("PASS planner proposal, exact-release operator smoke and activation, stale/fake/unsupported refusal, stable active-job pin")
if __name__=="__main__":
    main()
