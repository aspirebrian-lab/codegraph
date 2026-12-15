"""The whole command on a small git repository: build, branches, queries."""
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

GIT = ["git", "-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false"]
ROOT = Path(__file__).resolve().parent.parent


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text).lstrip("\n"), encoding="utf-8")


class Cli(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name)
        cls.repo, cls.cache = base / "repo", base / "cache"
        repo = cls.repo
        write(repo / "app" / "__init__.py", "")
        write(repo / "app" / "core.py", '''
            def price(n):
                """The price of n pens."""
                return n * 2


            def total(items):
                return sum(price(i) for i in items)
        ''')
        write(repo / "app" / "shop.py", '''
            from .core import total


            def checkout(items):
                return total(items)
        ''')
        cls.git("init", "-q", "-b", "main")
        cls.git("add", "-A")
        cls.git("commit", "-q", "-m", "base")
        cls.git("checkout", "-q", "-b", "feat/cheaper")
        text = (repo / "app" / "core.py").read_text(encoding="utf-8").replace("n * 2", "n * 1")
        (repo / "app" / "core.py").write_text(text, encoding="utf-8")
        cls.git("commit", "-q", "-am", "Cheaper pens")
        cls.git("checkout", "-q", "main")
        cls.built = cls.run_cli(str(repo), "--base", "main")

    @classmethod
    def tearDownClass(cls):
        subprocess.run(["git", "worktree", "prune"], cwd=cls.repo)
        cls.tmp.cleanup()

    @classmethod
    def git(cls, *args):
        subprocess.run([*GIT, *args], cwd=cls.repo, check=True, capture_output=True)

    @classmethod
    def run_cli(cls, *args):
        env = dict(os.environ, CODEGRAPH_CACHE=str(cls.cache), CODEGRAPH_HOME=str(cls.cache.parent / "home"), PYTHONPATH=str(ROOT),
                   CODEGRAPH_CONFIG=str(cls.cache.parent / "repos.json"))
        return subprocess.run([sys.executable, "-m", "codegraph", *args], cwd=cls.repo, env=env,
                              capture_output=True, text=True, encoding="utf-8")

    def test_page(self):
        self.assertEqual(self.built.returncode, 0, self.built.stderr)
        page = Path(self.built.stdout.strip())
        self.assertTrue(page.exists())
        html = page.read_text(encoding="utf-8")
        data = json.loads(html.split('<script id="data" type="application/json">', 1)[1].split("</script>", 1)[0])
        names = {n["name"] for n in data["nodes"]}
        self.assertTrue({"price()", "total()", "checkout()"} <= names)
        branch = {b["name"]: b for b in data["branches"]}["feat/cheaper"]
        self.assertIn("py:app/core.py:price", branch["changed"])
        self.assertIn("py:app/shop.py:checkout", branch["impact"])

    def test_queries(self):
        found = self.run_cli("find", "price")
        self.assertIn("app/core.py:1", found.stdout)
        node = self.run_cli("node", "total")
        self.assertIn("checkout()", node.stdout)
        self.assertIn("price()", node.stdout)
        impact = self.run_cli("impact", "price")
        self.assertIn("app/shop.py: checkout()", impact.stdout)
        branch = self.run_cli("branch", "cheaper")
        self.assertIn("app/core.py", branch.stdout)
        self.assertIn("price()", branch.stdout)

    def test_registered_name(self):
        added = self.run_cli("add", str(self.repo), "--name", "shop", "--key", "SHP")
        self.assertEqual(added.returncode, 0, added.stderr)
        listed = self.run_cli("repos")
        self.assertIn("shop", listed.stdout)
        self.assertIn("keys SHP", listed.stdout)
        self.assertIn("1 incoming branch", listed.stdout)
        elsewhere = dict(cwd=Path(self.tmp.name))
        found = subprocess.run([sys.executable, "-m", "codegraph", "find", "price", "--repo", "shop"],
                               env=dict(os.environ, CODEGRAPH_CACHE=str(self.cache), CODEGRAPH_HOME=str(self.cache.parent / "home"), PYTHONPATH=str(ROOT),
                                        CODEGRAPH_CONFIG=str(self.cache.parent / "repos.json")),
                               capture_output=True, text=True, encoding="utf-8", **elsewhere)
        self.assertIn("app/core.py:1", found.stdout, found.stderr)
        self.assertEqual(self.run_cli("remove", "shop").returncode, 0)

    def test_version(self):
        out = self.run_cli("--version")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertRegex(out.stdout.strip(), r"^codegraph \d+\.\d+\.\d+$")


if __name__ == "__main__":
    unittest.main()
