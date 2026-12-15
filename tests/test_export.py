"""`.codegraph/`: writing, reading back the same graph, and using it in place of a tool."""
import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path

from codegraph import __main__ as cli
from codegraph import export, rust
from codegraph.graph import Graph, Node

ROOT = Path(__file__).resolve().parent.parent
SCIP = ROOT / "tests" / "fixtures" / "rust" / "tiny.scip"
GIT = ["git", "-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false"]


def rust_graph() -> Graph:
    g = Graph("tiny", "main", "abc1234")
    rust.from_scip(g, str(SCIP))
    return g


def snapshot(folder: Path) -> dict:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


class WriteAndRead(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)

    def test_round_trip_is_exact(self):
        g = rust_graph()
        g.add(Node("py:app/x.py:Thing.run", "Thing.run()", "function", "python", "app/x.py", 3, 9,
                   "Runs\tit, with a tab", "app"))
        export.write(g, self.repo)
        back, meta = export.read(self.repo)
        self.assertEqual(meta["commit"], "abc1234")
        self.assertEqual(back.edges, g.edges)
        want = {k: asdict(v) for k, v in g.nodes.items()}
        want["py:app/x.py:Thing.run"]["doc"] = "Runs it, with a tab"  # tabs separate the fields
        self.assertEqual({k: asdict(v) for k, v in back.nodes.items()}, want)

    def test_again_gives_the_same_bytes(self):
        export.write(rust_graph(), self.repo)
        first = snapshot(self.repo / ".codegraph")
        back, _ = export.read(self.repo)
        export.write(back, self.repo)
        self.assertEqual(snapshot(self.repo / ".codegraph"), first)
        self.assertNotIn(b"\r\n", b"".join(first.values()))

    def test_readable_and_without_machine_data(self):
        export.write(rust_graph(), self.repo)
        text = (self.repo / ".codegraph" / "graph" / "tiny.txt").read_text(encoding="utf-8")
        self.assertIn("@src/lib.rs\trust", text)
        self.assertIn("\tBox1.new()\trs::impl#[Box1]new().", text)
        self.assertNotIn(str(Path.home()), text)

    def test_keys_stay_when_symbols_are_added(self):
        ids = [f"rs:x:f{i}()." for i in range(300)]
        before = export.keys_for(ids)
        after = export.keys_for(ids + ["rs:x:new()."])
        self.assertEqual({i: after[i] for i in ids}, before)
        self.assertEqual(len(set(after.values())), len(after))

    def test_shipped_graph_stands_in_for_a_missing_tool(self):
        shipped = rust_graph()
        fresh = Graph()
        fresh.add(Node("py:a.py:f", "f()", "function", "python", "a.py", 1, 2))
        cli.use_shipped(fresh, shipped, "rust", changed=[])
        self.assertIn("rs:tiny:run().", fresh.nodes)
        self.assertIn("py:a.py:f", fresh.nodes)
        self.assertEqual(fresh.edges, shipped.edges)

        partial = Graph()
        cli.use_shipped(partial, shipped, "rust", changed=["src/lib.rs"])
        self.assertEqual(partial.nodes, {})  # the only file changed: nothing stale is kept


class FreshClone(unittest.TestCase):
    """Export, commit, clone: the clone builds from `.codegraph/` without indexing."""

    def test_clone_uses_the_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "shop"
            (repo / "app").mkdir(parents=True)
            (repo / "app" / "core.py").write_text("def price(n):\n    return n * 2\n", encoding="utf-8")
            env = dict(os.environ, PYTHONPATH=str(ROOT), CODEGRAPH_CACHE=str(base / "cache"), CODEGRAPH_HOME=str(base / "home"),
                       CODEGRAPH_CONFIG=str(base / "repos.json"))

            def run(*args, cwd=repo):
                return subprocess.run(list(args), cwd=cwd, env=env, capture_output=True, text=True,
                                      encoding="utf-8")

            run(*GIT, "init", "-q", "-b", "main")
            run(*GIT, "add", "-A")
            run(*GIT, "commit", "-q", "-m", "base")
            out = run(sys.executable, "-m", "codegraph", "export")
            self.assertEqual(out.returncode, 0, out.stderr)
            run(*GIT, "add", ".codegraph")
            run(*GIT, "commit", "-q", "-m", "export")
            again = run(sys.executable, "-m", "codegraph", "export")
            self.assertIn("no change", again.stdout, again.stderr)

            run(*GIT, "clone", "-q", str(repo), str(base / "clone"), cwd=base)
            built = run(sys.executable, "-m", "codegraph", cwd=base / "clone")
            self.assertEqual(built.returncode, 0, built.stderr)
            self.assertIn("from .codegraph/", built.stderr)
            found = run(sys.executable, "-m", "codegraph", "find", "price", cwd=base / "clone")
            self.assertIn("app/core.py:1", found.stdout)
            run("git", "worktree", "prune")
            run("git", "worktree", "prune", cwd=base / "clone")


if __name__ == "__main__":
    unittest.main()
