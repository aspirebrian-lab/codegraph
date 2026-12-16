"""ASP-51: `export --check`, the workflow, and merges that never stop on `.codegraph/`."""
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from codegraph import workflow

ROOT = Path(__file__).resolve().parent.parent
GIT = ["git", "-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false"]


class Repo(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.repo = base / "shop"
        self.env = dict(os.environ, PYTHONPATH=str(ROOT), CODEGRAPH_CACHE=str(base / "cache"), CODEGRAPH_HOME=str(base / "home"),
                        CODEGRAPH_CONFIG=str(base / "repos.json"))
        self.write("app/core.py", '''
            def price(n):
                return n * 2


            def total(items):
                return sum(price(i) for i in items)
        ''')
        self.git("init", "-q", "-b", "main")
        self.commit("base")

    def tearDown(self):
        self.git("worktree", "prune")

    def write(self, rel, text):
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text).lstrip("\n"), encoding="utf-8")

    def git(self, *args):
        return subprocess.run([*GIT, *args], cwd=self.repo, capture_output=True, text=True, encoding="utf-8")

    def commit(self, msg):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)

    def cg(self, *args):
        return subprocess.run([sys.executable, "-m", "codegraph", *args], cwd=self.repo, env=self.env,
                              capture_output=True, text=True, encoding="utf-8")


class Check(Repo):
    def test_missing_then_fresh_then_stale(self):
        out = self.cg("export", "--check", "--base", "HEAD")
        self.assertEqual(out.returncode, 1)
        self.assertIn("no .codegraph/ yet", out.stdout)

        self.cg("export", "--base", "HEAD")
        self.commit("export")
        fresh = self.cg("export", "--check", "--base", "HEAD")
        self.assertEqual(fresh.returncode, 0, fresh.stdout + fresh.stderr)
        self.assertIn("is current", fresh.stdout)

        self.write("app/shop.py", '''
            from .core import total


            def checkout(items):
                return total(items)
        ''')
        self.commit("checkout")
        stale = self.cg("export", "--check", "--base", "HEAD")
        self.assertEqual(stale.returncode, 1)
        self.assertIn("app/shop.py: missing", stale.stdout)
        self.assertIn("out of date", stale.stdout)


class Notes(Repo):
    def test_a_language_from_the_export_is_only_a_note_when_files_were_left_out(self):
        self.write("shop/types.mko", "type Pen\n    Text name\n")
        self.commit("a Marteko file")
        self.cg("export", "--base", "HEAD")
        self.commit("export")
        self.write("app/extra.py", "def extra():\n    return 1\n")
        self.commit("python only")
        env = {k: v for k, v in self.env.items() if k != "CODEGRAPH_MARTEKO"}  # no Marteko server
        built = subprocess.run([sys.executable, "-m", "codegraph", "--base", "HEAD"], cwd=self.repo, env=env,
                               capture_output=True, text=True, encoding="utf-8")
        self.assertIn("marteko: from .codegraph/", built.stderr)
        self.assertNotIn("left out", built.stderr)
        summary = json.loads((Path(built.stdout.strip()).parent / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual([n for n in summary["notes"] if "left out" in n], [])

        self.write("shop/types.mko", "type Pen\n    Text name\n    Number price\n")
        self.commit("change the Marteko file")
        again = subprocess.run([sys.executable, "-m", "codegraph", "--base", "HEAD"], cwd=self.repo, env=env,
                               capture_output=True, text=True, encoding="utf-8")
        self.assertIn("1 changed file(s) left out", again.stderr)


class Merge(Repo):
    def test_two_branches_that_both_export_merge_without_a_stop(self):
        self.cg("export", "--base", "HEAD")
        self.commit("export")
        self.git("checkout", "-q", "-b", "one")
        self.write("app/core.py", "def price(n):\n    return n * 3\n\n\ndef total(items):\n    return 0\n\n\ndef one():\n    return 1\n")
        self.commit("one")
        self.cg("export", "--base", "HEAD")
        self.commit("export one")
        self.git("checkout", "-q", "main")
        self.git("checkout", "-q", "-b", "two")
        self.write("app/core.py", "def price(n):\n    return n * 2\n\n\ndef total(items):\n    return sum(price(i) for i in items)\n\n\ndef two():\n    return 2\n")
        self.commit("two")
        self.cg("export", "--base", "HEAD")
        self.commit("export two")
        self.git("checkout", "-q", "one")
        merged = self.git("merge", "-q", "--no-edit", "two")
        conflicts = self.git("diff", "--name-only", "--diff-filter=U").stdout.split()
        self.assertFalse([c for c in conflicts if c.startswith(".codegraph/")], merged.stdout + merged.stderr)


class Workflow(unittest.TestCase):
    def test_for_a_python_repository(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
            text = workflow.text(repo, "main")
        self.assertIn("branches: [main]", text)
        self.assertIn('paths-ignore: [".codegraph/**"]', text)
        self.assertIn("contents: write", text)
        self.assertIn('pip install "git+https://github.com/aspirebrian-lab/codegraph"', text)
        self.assertNotIn("secrets.", text)
        self.assertIn("codegraph export --base HEAD", text)
        # `git pull --rebase` commits too, when someone else's merge came in between.
        self.assertLess(text.index("git config user.name"), text.index("git pull --rebase"))
        self.assertNotIn("rust-analyzer", text)
        self.assertNotIn("\t", text)

    def test_for_codegraph_itself(self):
        text = workflow.text(ROOT, "main")
        self.assertIn("pip install .", text)
        self.assertNotIn("CODEGRAPH_TOKEN", text)


if __name__ == "__main__":
    unittest.main()
