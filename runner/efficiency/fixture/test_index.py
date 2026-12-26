import unittest
from index import Index


class Lookup(unittest.TestCase):
    def test_empty(self):
        self.assertIsNone(Index([]).get(4))

    def test_edges(self):
        data = [(-1, 0), (2, 1), (9, 7)]
        index = Index(data)
        self.assertEqual([index.get(k) for k in (-2, -1, 0, 2, 9, 10)],
                         [None, 0, None, 1, 7, None])
        self.assertEqual(data, [(-1, 0), (2, 1), (9, 7)])


if __name__ == "__main__":
    unittest.main()
