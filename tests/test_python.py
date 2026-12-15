import tempfile
import textwrap
import unittest
from pathlib import Path

from codegraph import python
from codegraph.graph import Graph

FILES = {
    "pkg/__init__.py": "",
    "pkg/store.py": '''
        """Where boxes live."""


        class Box:
            """A box."""

            def put(self, item):
                self.check(item)
                return item

            def check(self, item):
                return item is not None


        def make():
            return Box()
    ''',
    "pkg/use.py": '''
        import json

        from .store import Box, make
        from . import store


        def fill(box: Box):
            box.put(1)
            json.dumps({})


        def build():
            b = make()
            other = Box()
            other.put(2)
            store.make()
            b.get("x")
    ''',
    "pkg/loose.py": '''
        def anything(x):
            x.put(3)
            x.append(4)
    ''',
    "pkg/broken.py": "def (:\n",
}


class PythonAdapter(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        root = Path(cls.dir.name)
        for rel, text in FILES.items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(textwrap.dedent(text).lstrip("\n"))
        cls.g = Graph()
        cls.log = []
        python.build(cls.g, root, log=cls.log.append)

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def edge(self, src, dst):
        return {(k, r) for s, d, k, r in self.g.edges if s == f"py:{src}" and d == f"py:{dst}"}

    def test_nodes(self):
        box = self.g.nodes["py:pkg/store.py:Box"]
        self.assertEqual((box.kind, box.line, box.end, box.doc, box.group), ("class", 4, 12, "A box.", "pkg"))
        self.assertEqual(self.g.nodes["py:pkg/store.py:Box.put"].name, "Box.put()")
        self.assertEqual(self.g.nodes["file:pkg/store.py"].doc, "Where boxes live.")

    def test_self_and_annotation(self):
        self.assertEqual(self.edge("pkg/store.py:Box.put", "pkg/store.py:Box.check"), {("calls", "exact")})
        self.assertEqual(self.edge("pkg/use.py:fill", "pkg/store.py:Box.put"), {("calls", "exact")})
        self.assertEqual(self.edge("pkg/use.py:fill", "pkg/store.py:Box"), {("uses", "exact")})

    def test_imports_and_construction(self):
        self.assertEqual(self.edge("pkg/use.py:build", "pkg/store.py:make"), {("calls", "exact")})
        self.assertEqual(self.edge("pkg/use.py:build", "pkg/store.py:Box.put"), {("calls", "exact")})

    def test_by_name_only_when_unique_and_not_common(self):
        self.assertEqual(self.edge("pkg/loose.py:anything", "pkg/store.py:Box.put"), {("calls", "name")})
        self.assertFalse(any(d.endswith(".append") for _, d, _, _ in self.g.edges))

    def test_broken_file_is_skipped(self):
        self.assertNotIn("file:pkg/broken.py", self.g.nodes)
        self.assertTrue(any("pkg/broken.py" in line for line in self.log))


if __name__ == "__main__":
    unittest.main()
