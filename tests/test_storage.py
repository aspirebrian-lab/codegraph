"""Storage and scan mode per repository: local or in the repository, STATUS.md, moving."""
import argparse
import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from codegraph import __main__ as cli
from codegraph import export, repos, storage

GIT = ["git", "-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false"]


def make_repo(base: Path) -> Path:
    repo = base / "shop"
    (repo / "app").mkdir(parents=True)
    (repo / "app" / "core.py").write_text("def price(n):\n    return n * 2\n", encoding="utf-8")
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "base"]):
        subprocess.run([*GIT, *args], cwd=repo, check=True, capture_output=True)
    return repo.resolve()


def files_in(folder: Path) -> dict:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {"CODEGRAPH_HOME": str(self.base / "home"),
                                           "CODEGRAPH_CONFIG": str(self.base / "config" / "repos.json"),
                                           "CODEGRAPH_CACHE": str(self.base / "cache")})
        env.start()
        self.addCleanup(env.stop)
        self.repo = make_repo(self.base)
        self.home = self.base / "home"

    def refresh(self, *extra):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            cli.refresh_command([str(self.repo), "--no-lsp", *extra])
        return out.getvalue()

    def tracked(self) -> str:
        return subprocess.run(["git", "status", "--porcelain", "-uall"], cwd=self.repo, capture_output=True,
                              text=True).stdout


class Settings(Base):
    def test_defaults_without_entry_or_settings(self):
        self.assertEqual(storage.storage_of(self.repo, None), "local")
        self.assertEqual(storage.scan_of(None), "manual")
        self.assertEqual(storage.status_dir(self.repo, None), self.home / "shop")
        (self.repo / ".codegraph").mkdir()
        (self.repo / ".codegraph" / "meta.json").write_text("{}", encoding="utf-8")
        self.assertEqual(storage.storage_of(self.repo, {"name": "shop"}), "repo")
        self.assertEqual(storage.status_dir(self.repo, {"name": "shop"}), self.repo / ".codegraph")
        self.assertEqual(storage.storage_of(self.repo, {"name": "shop", "storage": "local"}), "local")

    def test_old_entries_are_still_read(self):
        path = self.base / "config" / "repos.json"
        path.parent.mkdir()
        path.write_text(json.dumps({"ASP": str(self.repo)}), encoding="utf-8")  # the first format
        (old,) = repos.load()
        self.assertNotIn("storage", old)
        self.assertEqual(storage.scan_of(old), "manual")
        path.write_text(json.dumps({"repos": [{"name": "shop", "path": str(self.repo), "keys": ["asp"]}]}),
                        encoding="utf-8")
        (old,) = repos.load()
        self.assertEqual((old["keys"], storage.storage_of(self.repo, old)), (["ASP"], "local"))
        path.write_text(json.dumps({"repos": [{"name": "shop", "path": str(self.repo), "storage": "cloud",
                                               "scan": "auto"}]}), encoding="utf-8")
        (odd,) = repos.load()
        self.assertEqual((storage.storage_of(self.repo, odd), storage.scan_of(odd)), ("local", "auto"))

    def test_add_sets_and_updates_both_settings(self):
        with contextlib.redirect_stdout(io.StringIO()):
            cli.manage(["add", str(self.repo), "--storage", "local", "--scan", "auto"])
            cli.manage(["add", str(self.repo), "--scan", "manual"])
        (e,) = repos.load()
        self.assertEqual((e["storage"], e["scan"]), ("local", "manual"))
        with self.assertRaises(ValueError):
            repos.add(str(self.repo), storage="cloud")


class Scan(Base):
    def test_local_never_writes_into_the_repo(self):
        repos.add(str(self.repo), storage="local")
        line = self.refresh()
        self.assertEqual(self.tracked(), "")
        self.assertFalse((self.repo / ".codegraph").exists())
        have = files_in(self.home / "shop")
        self.assertIn("STATUS.md", have)
        self.assertIn("meta.json", have)
        self.assertTrue(any(k.startswith("graph/") for k in have))
        self.assertNotIn(b"\r\n", b"".join(have.values()))
        self.assertEqual(line.count("\n"), 1)  # quiet: one line
        self.assertIn("storage local", line)

    def test_repo_storage_scan_never_writes_into_the_repo(self):
        # .codegraph/ is written by `codegraph export` and the GitHub workflow, never by a scan:
        # a scan from the page must not leave the working tree changed (it blocked `git pull`).
        repos.add(str(self.repo), storage="repo", scan="auto")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            cli.export_command([str(self.repo), "--no-lsp"])
        subprocess.run([*GIT, "add", "-A"], cwd=self.repo, check=True, capture_output=True)
        subprocess.run([*GIT, "commit", "-q", "-m", "export"], cwd=self.repo, check=True, capture_output=True)
        (self.repo / "app" / "more.py").write_text("def more():\n    return 1\n", encoding="utf-8")
        subprocess.run([*GIT, "add", "-A"], cwd=self.repo, check=True, capture_output=True)
        subprocess.run([*GIT, "commit", "-q", "-m", "more"], cwd=self.repo, check=True, capture_output=True)
        before = files_in(self.repo / ".codegraph")
        line = self.refresh("--force")
        self.assertEqual(self.tracked(), "")
        self.assertEqual(files_in(self.repo / ".codegraph"), before)
        self.assertFalse((self.home / "shop").exists())
        self.assertIn("codegraph export", line)

    def test_status_content(self):
        repos.add(str(self.repo), storage="local")
        self.refresh()
        text = (self.home / "shop" / "STATUS.md").read_text(encoding="utf-8")
        commit = subprocess.run(["git", "rev-parse", "main"], cwd=self.repo, capture_output=True,
                                text=True).stdout.strip()
        for want in ("- Repository: shop", f"- Base: main @ {commit[:7]}", "- Languages: python",
                     "- Graph: 2 nodes, 0 connections", "- Incoming branches: 0", "- Notes: none",
                     "- Storage: local", "- Scan: manual", "Scanned: "):
            self.assertIn(want, text)

    def test_status_md_is_deterministic_and_lists_branches_and_notes(self):
        summary = {"repo": "shop", "base": "main", "commit": "abcdef123456", "built": "2026-01-02 03:04",
                   "nodes": 9, "connections": 4, "languages": ["python", "rust"],
                   "branches": [{"name": "feat/x", "changed": 3, "affected": 5}],
                   "notes": ["rust: rust-analyzer not found; skipped"]}
        entry = {"name": "shop", "storage": "repo", "scan": "auto"}
        text = storage.status_md(summary, entry)
        self.assertEqual(text, storage.status_md(dict(summary), dict(entry)))
        for want in ("Base: main @ abcdef1", "Languages: python, rust", "9 nodes, 4 connections",
                     "  - feat/x: 3 changed, 5 affected", "  - rust: rust-analyzer not found; skipped",
                     "Storage: repo", "Scan: auto", "Scanned: 2026-01-02 03:04"):
            self.assertIn(want, text)
        later = storage.status_md(dict(summary, built="2027-05-06 07:08"), entry)
        self.assertEqual(storage._without_time(later), storage._without_time(text))

    def test_scanning_again_gives_no_diff_and_check_ignores_the_time(self):
        repos.add(str(self.repo), storage="local")
        self.refresh()
        folder = self.home / "shop"
        first = files_in(folder)
        status = folder / "STATUS.md"
        status.write_bytes(status.read_bytes().replace(b"Scanned: ", b"Scanned: 1999-01-01 00:00 old "))
        graph, _ = storage.read(self.repo, repos.for_path(str(self.repo)))
        self.assertEqual(export.check_in(graph, folder), [])  # only STATUS.md differs
        self.refresh("--force")
        self.assertEqual(files_in(folder)["meta.json"], first["meta.json"])
        # a new scan time alone does not rewrite the file
        status.write_bytes(first["STATUS.md"].replace(b"Scanned: ", b"Scanned: 1999 "))
        self.refresh()
        self.assertIn(b"Scanned: 1999 ", status.read_bytes())

    def test_next_run_builds_from_the_local_folder_without_indexing(self):
        repos.add(str(self.repo), storage="local")
        self.refresh()
        lines = []
        args = argparse.Namespace(repo=str(self.repo), no_lsp=True)
        commit = subprocess.run(["git", "rev-parse", "main"], cwd=self.repo, capture_output=True,
                                text=True).stdout.strip()
        with mock.patch.object(cli, "log", lines.append), mock.patch.object(
                cli, "ADAPTERS", [("boom", lambda wt: True, mock.Mock(side_effect=AssertionError))]):
            graph = cli.index_base(self.repo, self.base / "cache2", "main", commit, args)
        self.assertTrue(any("from " + str(self.home / "shop") in l for l in lines), lines)
        self.assertIn("py:app/core.py:price", " ".join(graph.nodes))


class Moving(Base):
    def test_local_to_repo_and_back(self):
        repos.add(str(self.repo), storage="local")
        self.refresh()
        entry = repos.for_path(str(self.repo))
        local = files_in(self.home / "shop")
        lines = storage.move(self.repo, entry, "repo")
        self.assertEqual(files_in(self.repo / ".codegraph"), local)
        self.assertFalse((self.home / "shop").exists())
        self.assertEqual(repos.for_path(str(self.repo))["storage"], "repo")
        self.assertTrue(any("git add .codegraph" in l for l in lines), lines)

        lines = storage.move(self.repo, repos.for_path(str(self.repo)), "local")
        self.assertEqual(files_in(self.home / "shop"), local)
        self.assertTrue((self.repo / ".codegraph" / "meta.json").exists())  # tracked by git: the user removes it
        self.assertTrue(any("git rm -r .codegraph" in l for l in lines), lines)
        self.assertEqual(storage.storage_of(self.repo, repos.for_path(str(self.repo))), "local")

    def test_move_without_files_says_to_scan(self):
        lines = storage.move(self.repo, None, "repo")
        self.assertIn("codegraph export", lines[0])  # .codegraph/ is written by export, not by a scan
        self.assertEqual(repos.for_path(str(self.repo))["storage"], "repo")

    def test_add_with_other_storage_moves(self):
        repos.add(str(self.repo), storage="local")
        self.refresh()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.manage(["add", str(self.repo), "--storage", "repo"])
        self.assertTrue((self.repo / ".codegraph" / "meta.json").exists())
        self.assertIn("git add .codegraph", out.getvalue())

    def test_bad_target(self):
        with self.assertRaises(ValueError):
            storage.move(self.repo, None, "cloud")


if __name__ == "__main__":
    unittest.main()
