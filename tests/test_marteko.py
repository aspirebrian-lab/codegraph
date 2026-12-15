import unittest
from pathlib import Path

from codegraph import lsp, marteko
from codegraph.graph import Graph

ROOT = Path(__file__).parent / "fixtures" / "marteko"


class MartekoWithoutServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.g = Graph()
        marteko.build(cls.g, ROOT, use_lsp=False, log=lambda _: None)

    def test_declarations(self):
        pen = self.g.nodes["mko:shop/types.mko:2"]
        self.assertEqual((pen.name, pen.kind, pen.end, pen.group), ("Pen", "type", 4, "shop"))
        self.assertEqual(self.g.nodes["mko:shop/types.mko:7"].name, "PenRules.cheap")
        self.assertEqual(self.g.nodes["mko:shop/buy.mko:1"].kind, "action")

    def test_paths_use_slashes(self):
        self.assertTrue(all("\\" not in n.file for n in self.g.nodes.values()))

    def test_uses_by_name(self):
        edges = {(s, d, r) for s, d, k, r in self.g.edges if k != "contains"}
        self.assertIn(("mko:shop/buy.mko:1", "mko:shop/types.mko:2", "name"), edges)
        self.assertIn(("mko:shop/buy.mko:1", "mko:shop/types.mko:6", "name"), edges)


class FileUris(unittest.TestCase):
    def test_round_trip(self):
        path = (ROOT / "shop" / "types.mko").resolve()
        self.assertEqual(Path(lsp.path_of(path.as_uri())), path)


if __name__ == "__main__":
    unittest.main()
