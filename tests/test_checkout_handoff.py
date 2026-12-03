import io
import json
import tarfile
import unittest
from uuid import uuid4

from arc_lab import checkout_handoff as h


def tree(source, lock=b"fixed"):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w") as tar:
        for name, data in [("src/main.rs",source),("Cargo.lock",lock)]:
            info=tarfile.TarInfo(name)
            info.size=len(data)
            tar.addfile(info,io.BytesIO(data))
    return output.getvalue()


class CheckoutHandoff(unittest.TestCase):
    def test_exact_binding_and_inventory(self):
        bound=h.binding(str(uuid4()),"a"*40,"b"*64,"src/main.rs",b"before")
        frame=h.pack(bound,tree(b"before"),tree(b"after"))
        self.assertEqual(h.receive(frame,bound,b"before")["source"],"after")
        with self.assertRaises(ValueError): h.pack(bound,tree(b"before"),tree(b"after",b"other"))
        with self.assertRaises(ValueError): h.pack(bound,tree(b"before"),tree(b"before"))
        for invalid in [b"",frame+frame,frame[:-1],frame.replace(b'"version": 1',b'"version": 1,"version": 1'),
                        json.dumps(dict(json.loads(frame),sha256="0"*64)).encode()]:
            with self.assertRaises(ValueError): h.receive(invalid,bound,b"before")
        with self.assertRaises(ValueError): h.receive(frame,dict(bound,operation=str(uuid4())),b"before")
