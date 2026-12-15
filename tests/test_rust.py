import unittest
from pathlib import Path

from codegraph import rust
from codegraph.graph import Graph

# tiny.scip is `rust-analyzer scip` of the crate next to it (Cargo.toml, lib.rs as src/lib.rs).
SCIP = Path(__file__).parent / "fixtures" / "rust" / "tiny.scip"


class RustFromScip(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.g = Graph()
        rust.from_scip(cls.g, str(SCIP))

    def test_names_kinds_and_ranges(self):
        new = self.g.nodes["rs:tiny:impl#[Box1]new()."]
        self.assertEqual((new.name, new.kind, new.line, new.end, new.doc), ("Box1.new()", "function", 9, 12, "Makes a box."))
        self.assertEqual(self.g.nodes["rs:tiny:Box1#"].kind, "type")
        self.assertEqual(self.g.nodes["rs:tiny:Box1#value."].name, "Box1.value")
        self.assertIn("file:src/lib.rs", self.g.nodes)

    def test_calls_are_exact(self):
        edges = {(s, d, k, r) for s, d, k, r in self.g.edges}
        self.assertIn(("rs:tiny:run().", "rs:tiny:impl#[Box1]new().", "calls", "exact"), edges)
        self.assertIn(("rs:tiny:impl#[Box1]double().", "rs:tiny:helper().", "calls", "exact"), edges)


if __name__ == "__main__":
    unittest.main()
