import unittest
from arc_lab.bounded_loop import encode,digest
from campaigns.jev.handoff import compact,checkpoint

class Handoff(unittest.TestCase):
    def setUp(self):
        self.row=dict(choice="worker:a",evidence_sha256="b"*64,
                      summary=dict(verdict="passed",count=3,raw="private scorer output"))
        self.p=dict(commission=dict(brief="approved brief",original_sha256="a"*64,
                    filtered_sha256=digest(b"approved brief"),pending_tasks=["test-citations"],
                    prior_report=dict(results=[self.row]),architecture_clarification="card first"),
                    results=[],available={"worker:a":"scoped task"},turn=1,instructions="decide")
    def test_dedup_and_rotation(self):
        self.p["results"]=[self.row]
        x=compact(self.p)
        self.assertEqual(x["history"],{})
        self.assertEqual(x["delta"]["b"*64],("worker:a",dict(count=3,verdict="passed")))
        self.assertEqual(x["state"]["pending_tasks"],["test-citations"])
        self.p["commission"]["prior_report"]=dict(compact_state=checkpoint(x,[]))
        self.p["results"]=[]
        y=compact(self.p,["b"*64])
        self.assertEqual(x["00_contract"],y["00_contract"])
        self.assertEqual(y["history"],x["delta"])
        self.assertNotIn(b'private scorer output',encode(y))
    def test_closing_and_limits(self):
        end=compact(dict(task_id="t",result=self.row,instructions="stop"))
        self.assertEqual(end["result"]["summary"]["verdict"],"passed")
        self.assertNotIn("available",end)
        with self.assertRaises(ValueError):compact(self.p,["unknown"])
        self.p["commission"]["new_gate"]="sealed"
        with self.assertRaises(ValueError):compact(self.p)
        del self.p["commission"]["new_gate"]
        self.p["instructions"]="x"*65536
        with self.assertRaises(ValueError):compact(self.p)

    def test_finished_report_is_replayed_without_another_call(self):
        import sqlite3
        from unittest.mock import Mock
        from arc_lab.bounded_loop import run
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        planner=Mock(return_value=({"choice":"stop","rationale":"done","prediction":"none",
                                    "alternatives":"no trial"},{}))
        args=(db,self.p["commission"],{},planner,None)
        first=run(*args,prepare_packet=compact,checkpoint_packet=checkpoint)
        self.assertEqual(first["state"],"stopped")
        self.assertIn("b"*64,first["compact_state"]["evidence"])
        second=run(*args,prepare_packet=compact,checkpoint_packet=checkpoint)
        self.assertEqual(first["state"],second["state"])
        planner.assert_called_once()

    def test_model_selects_bounded_recall(self):
        import sqlite3
        from arc_lab.bounded_loop import run
        from campaigns.jev.handoff import recall_delta, attach_recall
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        key=self.row["evidence_sha256"]
        choices=iter([f"recall:{key}:count",f"recall:{key}:count",f"recall:{key}:absent","stop"])
        packets=[]
        def planner(packet):
            packets.append(packet)
            return (dict(choice=next(choices),prediction="p",rationale="r",alternatives="a"),
                    dict(thread=str(len(packets)),usage=dict(input_tokens=5,output_tokens=1)))
        result=run(db,self.p["commission"],{},planner,None,token_limit=1000,
                   prepare_packet=compact,checkpoint_packet=checkpoint,
                   lookup=recall_delta,attach_lookup=attach_recall)
        self.assertEqual(result["state"],"stopped")
        self.assertEqual([p["recall_delta"]["status"] for p in packets[1:]],
                         ["found","duplicate","unavailable"])
        self.assertEqual(packets[1]["history"][key],self.row["choice"])
        self.assertEqual(packets[1]["recall_delta"]["values"],{"count":3})
        self.assertNotIn("values",packets[2]["recall_delta"])
        self.assertTrue(all(p["history"][key]==self.row["choice"] for p in packets[1:]))
        self.assertFalse(any(p["delta"] for p in packets))
        self.assertEqual(result["experiments"],0)
        self.row["summary"]={f"metric{i}":i for i in range(33)}
        self.assertEqual(recall_delta(self.p["commission"],packets[0],f"recall:{key}:all",set())["status"],"narrow_query")
