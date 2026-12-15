"""`codegraph setup` and `codegraph doctor` on temporary git repositories."""
import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from codegraph import repos, setup

GIT = ["git", "-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false"]
HAS_STORAGE = setup._optional("storage") is not None


def git(repo, *args):
    subprocess.run([*GIT, *args], cwd=repo, check=True, capture_output=True)


def tree(folder: Path) -> dict:
    return {str(p.relative_to(folder)): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


class SetupCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.repo, self.home, self.cfg = base / "app", base / "home", base / "config" / "repos.json"
        env = {"CODEGRAPH_HOME": str(self.home), "CODEGRAPH_CONFIG": str(self.cfg),
               "CODEGRAPH_CACHE": str(base / "cache")}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(self.tmp.cleanup)
        (self.repo / "app").mkdir(parents=True)
        (self.repo / "app" / "__init__.py").write_text("")
        (self.repo / "app" / "core.py").write_text("def price(n):\n    return n * 2\n\n\ndef total(i):\n    return price(i)\n")
        git(self.repo, "init", "-q", "-b", "aspirebrian/asp-12-start")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "base")
        git(self.repo, "branch", "main")
        git(self.repo, "checkout", "-q", "main")

    def setup(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            setup.main([str(self.repo), *args])
        return out.getvalue()

    def json(self, *args):
        return json.loads(self.setup("--json", *args))


class Setup(SetupCase):
    def test_without_answers_it_asks_for_them_and_changes_nothing(self):
        r = self.json()
        self.assertEqual(r["needs"], ["storage", "scan"])
        self.assertFalse((self.repo / ".codegraph").exists())
        self.assertFalse(self.cfg.exists())
        self.assertEqual(r["proposed_key"], "ASP")

    def test_new_repo_in_the_repository_then_all_set(self):
        r = self.json("--storage", "repo", "--scan", "auto", "--workflow", "yes", "--claude-md", "no")
        self.assertTrue((self.repo / ".codegraph" / "meta.json").exists())
        self.assertTrue((self.repo / ".github" / "workflows" / "codegraph.yml").exists())
        self.assertEqual(repos.load()[0]["keys"], ["ASP"])
        self.assertEqual(r["status"], "current")
        self.assertIn(".codegraph", r["commit"][0])
        before = (tree(self.repo / ".codegraph"), self.cfg.read_bytes())
        again = self.setup("--storage", "repo", "--scan", "auto", "--workflow", "yes", "--claude-md", "no")
        self.assertIn("all set", again)
        self.assertEqual(before, (tree(self.repo / ".codegraph"), self.cfg.read_bytes()))

    @unittest.skipUnless(HAS_STORAGE, "local storage needs codegraph.storage (ASP-60)")
    def test_new_repo_local_then_all_set(self):
        self.json("--storage", "local", "--scan", "manual", "--claude-md", "no")
        self.assertTrue((self.home / "app").exists())
        self.assertFalse((self.repo / ".codegraph").exists())
        before = (tree(self.home), self.cfg.read_bytes())
        self.assertIn("all set", self.setup("--storage", "local", "--scan", "manual", "--claude-md", "no"))
        self.assertEqual(before, (tree(self.home), self.cfg.read_bytes()))

    def test_takes_over_an_existing_status_file_without_questions(self):
        self.json("--storage", "repo", "--scan", "manual", "--claude-md", "no")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "export")
        self.cfg.unlink()  # a new computer: the list is empty, the repository has its status file
        r = self.json()
        self.assertTrue(r["taken_over"])
        self.assertEqual((r["storage"], r["needs"], r["status"]), ("repo", [], "current"))
        self.assertEqual(repos.load()[0]["name"], "app")

    def test_takeover_reports_stale_files(self):
        self.json("--storage", "repo", "--scan", "manual", "--claude-md", "no")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "export")
        (self.repo / "app" / "core.py").write_text("def price(n):\n    return n\n")
        git(self.repo, "commit", "-q", "-am", "change")
        r = self.json()
        self.assertEqual((r["status"], r["stale"]), ("stale", 1))


class Workflow(SetupCase):
    """Storing .codegraph/ in the repository does not mean automating it: the workflow is its own choice."""

    def test_repo_storage_and_auto_scan_do_not_add_the_workflow_by_themselves(self):
        r = self.json("--storage", "repo", "--scan", "auto", "--claude-md", "no")
        self.assertTrue((self.repo / ".codegraph" / "meta.json").exists())
        self.assertFalse((self.repo / ".github" / "workflows" / "codegraph.yml").exists())
        self.assertEqual(r["workflow"], "offered")
        self.assertIn("--workflow yes", r["workflow_offer"])

    def test_no_keeps_it_off_and_the_block_says_export_keeps_it_current(self):
        r = self.json("--storage", "repo", "--scan", "manual", "--workflow", "no", "--claude-md", "yes")
        self.assertEqual(r["workflow"], "off")
        self.assertFalse((self.repo / ".github" / "workflows" / "codegraph.yml").exists())
        text = (self.repo / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertIn("no GitHub workflow updates it", text)

    def test_turn_on_later_then_off_again(self):
        self.json("--storage", "repo", "--scan", "manual", "--workflow", "no", "--claude-md", "yes")
        r = self.json("--workflow", "yes", "--claude-md", "yes")
        self.assertTrue((self.repo / ".github" / "workflows" / "codegraph.yml").exists())
        self.assertIn("wrote .github/workflows/codegraph.yml", r["actions"])
        self.assertIn("the GitHub workflow writes it clean", (self.repo / "CLAUDE.md").read_text(encoding="utf-8"))
        self.assertTrue(any("codegraph.yml" in line for line in r["commit"]), r["commit"])
        self.assertIn("all set", self.setup("--claude-md", "yes"))  # on stays on, nothing asked
        r = self.json("--workflow", "no", "--claude-md", "yes")
        self.assertFalse((self.repo / ".github" / "workflows" / "codegraph.yml").exists())
        self.assertIn("removed .github/workflows/codegraph.yml", r["actions"])

    def test_local_storage_has_no_workflow(self):
        if not HAS_STORAGE:
            self.skipTest("local storage needs codegraph.storage")
        r = self.json("--storage", "local", "--scan", "manual", "--workflow", "yes", "--claude-md", "no")
        self.assertEqual(r["workflow"], "n/a")
        self.assertFalse((self.repo / ".github" / "workflows" / "codegraph.yml").exists())


class Doctor(SetupCase):
    def doctor(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            setup.doctor([])
        return out.getvalue()

    def test_finds_missing_tool_stale_status_and_workflow_off(self):
        self.json("--storage", "repo", "--scan", "manual", "--claude-md", "no")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "export")
        (self.repo / "Cargo.toml").write_text('[package]\nname = "x"\n')
        (self.repo / "app" / "core.py").write_text("def price(n):\n    return n\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "change")
        real = setup.shutil.which
        with mock.patch.object(setup.shutil, "which", lambda n: None if n == "rust-analyzer" else real(n)):
            out = self.doctor()
        self.assertIn("missing rust-analyzer (rustup component add rust-analyzer)", out)
        self.assertIn("2 files stale", out)
        self.assertIn("workflow  off (recommended: `codegraph setup --workflow yes`)", out)
        self.assertIn("CLAUDE.md block missing", out)

    def test_current_repo_with_workflow(self):
        self.json("--storage", "repo", "--scan", "auto", "--workflow", "yes", "--claude-md", "no")
        out = self.doctor()
        self.assertIn("status    current", out)
        self.assertIn("workflow  on", out)


if __name__ == "__main__":
    unittest.main()
