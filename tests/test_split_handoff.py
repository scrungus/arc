import importlib.util
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

HERE=Path(__file__).resolve().parents[1]/"runner/split-fixture"
with patch.dict(sys.modules),patch.object(sys,"path",[str(HERE),*sys.path]):
    import worker
    import rehearse


class SplitHandoff(TestCase):
    def test_stale_replay_deadline_and_outside_contract(self):
        op=str(uuid4())
        cap="1"*64
        init=dict(operation=op,path=worker.PATH,revision=worker.REV,cap=cap)
        first=dict(operation=op,cap=cap,seq=1,action="edit")
        for frames,times,expected in [
            ([dict(first,cap="2"*64)],[0,1],worker.BASE),
            ([dict(first,operation=str(uuid4()))],[0,1],worker.BASE),
            ([dict(first,action="logs")],[0,1],worker.BASE),
            ([dict(first,action="account/logout")],[0,1],worker.BASE),
            ([dict(first,path="elsewhere")],[0,1],worker.BASE),
            ([first,first],[0,1],worker.FINAL),
            ([first],[0,46],worker.BASE),
        ]:
            with TemporaryDirectory() as d,patch.object(worker,"read",side_effect=[init,*frames]),patch.object(worker,"emit") as emit,patch.object(worker.time,"monotonic",side_effect=times):
                with self.assertRaisesRegex(ValueError,"refused action"):
                    worker.main(d,expected_operation=op)
                self.assertEqual((Path(d)/worker.PATH).read_text(),expected)
                self.assertNotIn(cap,str(emit.call_args_list))

    def test_replay_stops_before_starting_transport(self):
        with TemporaryDirectory() as d:
            op=str(uuid4())
            (Path(d)/op).mkdir()
            with patch.object(rehearse.subprocess,"Popen") as start,self.assertRaises(FileExistsError):
                rehearse.main(Path(d),op)
            start.assert_not_called()
