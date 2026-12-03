import sqlite3
import unittest
from arc_lab import bounded_loop as loop, token_usage


class CatalogContinuation(unittest.TestCase):
    def setUp(self):
        self.meter=sqlite3.connect(":memory:")
        self.campaign,_=token_usage.campaign_scope(self.meter,100)
        self.spec={"id":"job-fixture","revision":"pinned"}
        self.calls=[]
        self.state=sqlite3.connect(":memory:")

    def run_case(self,state,commission,*,catalog=True,crash=False):
        key="worker:job-fixture"
        def planner(packet):
            self.calls.append("planner")
            return dict(choice=key,rationale="fixture",alternatives="stop",prediction="preserved"),dict(thread="planner",usage=dict(input_tokens=5,output_tokens=2))
        def dispatch(key,task,prediction):
            self.assertEqual(prediction,"preserved")
            self.calls.append("worker")
            if crash: raise RuntimeError("interrupted")
            return {"raw":1},{"verdict":"passed"}
        return loop.run(state,commission,{key:"allowed"},planner,None,predicted_dispatch=dispatch,
                        campaign_db=self.meter,campaign_id=self.campaign,token_limit=100,
                        emergency_max_calls=1,worker_catalog={"job-fixture":self.spec} if catalog else {},
                        catalog_pin="fixture")
    def test_successor_and_same_loop(self):
        first=self.run_case(self.state,{})
        self.assertEqual(self.calls,["planner"])
        successor=sqlite3.connect(":memory:")
        next_report=self.run_case(successor,dict(prior_report=first))
        self.assertEqual(next_report["resume_planner_calls"],0)
        self.assertEqual(self.run_case(self.state,{}),next_report)
        self.assertEqual(self.run_case(successor,dict(prior_report=first)),next_report)
        self.assertEqual(self.calls,["planner","worker"])
    def test_approval_usage_and_ambiguous_claim(self):
        first=self.run_case(self.state,{})
        with self.assertRaisesRegex(ValueError,"approved"):
            self.run_case(self.state,{},catalog=False)
        self.spec=dict(self.spec, revision="changed")
        with self.assertRaisesRegex(ValueError,"approved"):
            self.run_case(self.state,{})
        self.spec["revision"]="pinned"
        token_usage.reserve(self.meter,"unknown",100)
        with self.assertRaisesRegex(RuntimeError,"budget"):
            self.run_case(self.state,{})
        token_usage.observe(self.meter,"unknown","late",dict(input_tokens=1,output_tokens=1))
        with self.assertRaisesRegex(RuntimeError,"interrupted"):
            self.run_case(self.state,{},crash=True)
        with self.assertRaisesRegex(RuntimeError,"unresolved"):
            self.run_case(self.state,{})
        self.assertEqual(self.calls,["planner","worker"])
    def test_exhausted(self):
        self.run_case(self.state,{})
        token_usage.reserve(self.meter,"used",100)
        token_usage.observe(self.meter,"used","used",dict(input_tokens=94,output_tokens=1))
        with self.assertRaisesRegex(RuntimeError,"budget"):
            self.run_case(self.state,{})
        self.assertEqual(self.calls,["planner"])
