import io
import tarfile
import unittest

from arc_lab.tree_artifact import collect


def archive(entries):
    result = io.BytesIO()
    with tarfile.open(fileobj=result, mode="w") as output:
        for name, value in entries:
            member = tarfile.TarInfo(name)
            if value not in (tarfile.SYMTYPE,tarfile.LNKTYPE):
                member.size = len(value)
                output.addfile(member, io.BytesIO(value))
            else:
                member.type = value
                member.linkname = "src/main.rs"
                output.addfile(member)
    return result.getvalue()


class Collector(unittest.TestCase):
    def test_inventory_and_links(self):
        original = [("Cargo.lock", b"locked"), ("src/main.rs", b"before")]
        base = archive(original)
        candidate = [original[0], ("src/main.rs", b"after")]
        self.assertEqual(collect(base, archive(candidate), "src/main.rs"), b"after")
        for invalid in ([candidate[1]], [("Cargo.lock", b"wrong"), candidate[1]],
                        candidate+[("../outside", b"x")], candidate+[original[0]],
                        candidate+[("extra", b"x")], [original[0], ("src/main.rs",tarfile.SYMTYPE)],
                        [original[0], ("src/main.rs",tarfile.LNKTYPE)]):
            with self.assertRaises(ValueError):
                collect(base, archive(invalid), "src/main.rs")
