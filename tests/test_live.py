"""Incoming work stays live while the start page runs: new branches appear, merged ones go,
branches pushed elsewhere arrive by `git fetch`, and a moved base waits for the scan mode."""
import argparse
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from codegraph import __main__ as cli
from codegraph import live, repos, server

GIT = ["git", "-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false"]


def git(repo, *args):
    return subprocess.run([*GIT, *args], cwd=repo, check=True, capture_output=True, text=True).stdout


class Live(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.origin = base / "origin.git"
        git(base, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.repo = base / "shop"
        (self.repo / "app").mkdir(parents=True)
        (self.repo / "app" / "core.py").write_text(
            "def price(n):\n    return n * 2\n\n\ndef total(items):\n    return sum(price(i) for i in items)\n",
            encoding="utf-8")
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "base")
        git(self.repo, "remote", "add", "origin", str(self.origin))
        git(self.repo, "push", "-q", "-u", "origin", "main")
        self.env = mock.patch.dict(os.environ, {"CODEGRAPH_CONFIG": str(base / "repos.json"),
                                                "CODEGRAPH_CACHE": str(base / "cache"),
                                                "CODEGRAPH_HOME": str(base / "home")})
        self.env.start()
        repos.add(str(self.repo.resolve()), keys=["SHP"])
        cli._progress.quiet = True
        cli.build(str(self.repo), no_lsp=True)

    def tearDown(self):
        cli._progress.quiet = False
        self.env.stop()
        self.tmp.cleanup()

    def summary(self):
        return json.loads((cli.cache_of(self.repo.resolve()) / "summary.json").read_text(encoding="utf-8"))

    def branch(self, where, name, text="    return n * 3\n"):
        git(where, "checkout", "-q", "-b", name)
        core = where / "app" / "core.py"
        core.write_text(core.read_text(encoding="utf-8").replace("    return n * 2\n", text), encoding="utf-8")
        git(where, "commit", "-q", "-am", name)
        git(where, "checkout", "-q", "main")

    def watcher(self, scan="manual", offline=True):
        repos.add(str(self.repo.resolve()), keys=["SHP"], scan=scan)
        jobs = mock.Mock()
        jobs.get.return_value = None
        state = {"extra": {}, "jobs": jobs,
                 "args": argparse.Namespace(depth=2, no_lsp=True, offline=offline)}
        return server.Watcher(state), jobs

    def test_a_page_of_an_older_codegraph_is_written_again(self):
        root = self.repo.resolve()
        page = cli.cache_of(root) / "index.html"
        self.assertEqual(live.moved(root), "")
        os.utime(page, (1, 1))
        self.assertEqual(live.moved(root), "branches")
        self.assertTrue(cli.update_branches(str(root)))
        self.assertEqual(live.moved(root), "")

    def test_a_new_branch_appears_without_indexing(self):
        self.branch(self.repo, "faster")
        with mock.patch.object(cli, "index_base", side_effect=AssertionError("no indexing")):
            self.assertTrue(cli.update_branches(str(self.repo)))
        found = {b["name"]: b for b in self.summary()["branches"]}
        self.assertEqual(found["faster"]["changed"], 1)
        self.assertGreaterEqual(found["faster"]["affected"], 1)  # total() uses price()
        page = (cli.cache_of(self.repo.resolve()) / "index.html").read_text(encoding="utf-8")
        self.assertIn('"name":"faster"', page)

    def test_a_merged_branch_goes_and_a_new_one_still_lands_on_the_old_graph(self):
        self.branch(self.repo, "faster")
        git(self.repo, "merge", "-q", "--no-ff", "-m", "merge faster", "faster")
        # Built before the merge: the base moved on, the graph is the old one.
        (self.repo / "app" / "extra.py").write_text("X = 1\n", encoding="utf-8")
        git(self.repo, "checkout", "-q", "-b", "later")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "later")
        git(self.repo, "checkout", "-q", "main")
        cli.update_branches(str(self.repo))
        names = [b["name"] for b in self.summary()["branches"]]
        self.assertNotIn("faster", names)  # merged: no longer incoming
        later = next(b for b in self.summary()["branches"] if b["name"] == "later")
        self.assertEqual(later["changed"], 0)  # only a new file: nothing in the old graph changed

    def test_watcher_lays_new_branches_over_the_graph_in_manual_mode(self):
        w, jobs = self.watcher("manual")
        self.branch(self.repo, "faster")
        w.check("shop", str(self.repo), now=0)
        self.assertEqual([b["name"] for b in self.summary()["branches"]], ["faster"])
        jobs.start.assert_not_called()

    def test_moved_base_is_scanned_by_itself_only_with_scan_auto(self):
        (self.repo / "app" / "more.py").write_text("Y = 2\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "moved")
        w, jobs = self.watcher("manual")
        w.check("shop", str(self.repo), now=0)
        jobs.start.assert_not_called()
        w, jobs = self.watcher("auto")
        w.check("shop", str(self.repo), now=0)
        jobs.start.assert_called_once()

    def test_a_graph_of_an_older_codegraph_still_gets_new_branches(self):
        cache = cli.cache_of(self.repo.resolve())
        new = next(cache.glob("graph*.json"))
        commit = new.stem.split("-")[1]
        self.assertIn(f"indexed {commit[:7]} ", cli.describe(repos.load()[0]))
        new.rename(cache / f"graph-{commit}.json")  # the name 0.2.0 gave it
        self.branch(self.repo, "faster")
        w, jobs = self.watcher("manual")
        w.check("shop", str(self.repo), now=0)
        self.assertEqual([b["name"] for b in self.summary()["branches"]], ["faster"])
        jobs.start.assert_not_called()
        w, jobs = self.watcher("auto")
        w.check("shop", str(self.repo), now=0)
        jobs.start.assert_called_once()

    def test_a_branch_pushed_elsewhere_arrives_by_fetch(self):
        other = Path(self.tmp.name) / "colleague"
        git(Path(self.tmp.name), "clone", "-q", str(self.origin), str(other))
        self.branch(other, "pr-42")
        git(other, "push", "-q", "origin", "pr-42")
        w, _ = self.watcher("manual", offline=True)
        w.check("shop", str(self.repo), now=0)
        self.assertEqual(self.summary()["branches"], [])  # offline: not fetched
        w, _ = self.watcher("manual", offline=False)
        w.check("shop", str(self.repo), now=0)
        self.assertEqual([b["name"] for b in self.summary()["branches"]], ["pr-42"])
        w.check("shop", str(self.repo), now=10)  # no second fetch within FETCH seconds
        self.assertEqual(w.fetched["shop"], 0)

    def test_nothing_happens_mid_merge(self):
        w, jobs = self.watcher("auto")
        self.branch(self.repo, "faster")
        (Path(git(self.repo, "rev-parse", "--absolute-git-dir").strip()) / "MERGE_HEAD").write_text("x\n")
        w.check("shop", str(self.repo), now=0)
        self.assertEqual(self.summary()["branches"], [])


if __name__ == "__main__":
    unittest.main()
