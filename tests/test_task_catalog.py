import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from campaigns.jev import field_worker, task_catalog


class Catalog(unittest.TestCase):
    def test_registration_and_approval(self):
        example = Path(task_catalog.__file__).with_name("worker-catalog.json")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"tasks.json"
            for changes in ({"allowed_paths":["src/tests.rs"]},{"allowed_paths":["../lib.rs"]},
                            {"revision":"main"},{"repository":"example.invalid"},{"evaluator":"other"},
                            {"evaluator_sha256":"0"*64},{"command":"cargo"},{"field":"other"}):
                data = json.loads(example.read_bytes())
                data["tasks"][0].update(changes)
                path.write_text(json.dumps(data))
                with self.assertRaises(ValueError):
                    task_catalog.load(path, task_catalog.sha(path.read_bytes()))
            with self.assertRaises(ValueError):
                task_catalog.load(example,"0"*64)
            with patch.object(task_catalog, "PINS", {"field_worker.py":"0"*64}):
                with self.assertRaisesRegex(ValueError,"evaluator changed"):
                    task_catalog.load(example,task_catalog.sha(example.read_bytes()))

    def test_untrusted_worker_output(self):
        source={field_worker.PATH:b"sample"}
        base=dict(path=field_worker.PATH,base_sha256=task_catalog.sha(b"sample"),replacement="panic!()")
        with patch.object(field_worker.product,"sources",return_value=source), tempfile.TemporaryDirectory() as tmp:
            for answer in (base,dict(base,path="src/tests.rs"),dict(base,path="../lib.rs")):
                with self.assertRaises(ValueError):
                    field_worker.evaluate(answer,Path(tmp),{"field":"scope"})
            self.assertFalse((Path(tmp)/"candidate.patch").exists())
