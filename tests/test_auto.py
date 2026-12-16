"""The graph follows the work by itself: the hooks of the plugin, `codegraph refresh --auto`,
and the graph of the checked-out branch that find, node and impact read."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from codegraph import __main__ as cli
from codegraph import hook, live, query, repos
from tests.test_storage import Base, GIT

ROOT = Path(__file__).resolve().parent.parent


class Auto(Base):
    def setUp(self):
        super().setUp()
        repos.add(str(self.repo), keys=["SHP"], scan="auto")
        self.refresh()

    def git(self, *args, cwd=None):
        return subprocess.run([*GIT, *args], cwd=cwd or self.repo, check=True, capture_output=True, text=True).stdout

    def commit(self, name, text, message="work"):
        (self.repo / "app" / name).write_text(text, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def ask(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            query.run([*argv, "--repo", str(self.repo)], cli.locate)
        return out.getvalue()

    def auto(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            cli.refresh_command([str(self.repo), "--no-lsp", "--auto"])
        return out.getvalue() + err.getvalue()


class CatchUp(Auto):
    def test_a_commit_on_the_base_is_seen_and_nothing_is_printed(self):
        self.commit("tax.py", "def tax(n):\n    return n\n")
        self.assertEqual(self.auto(), "")
        self.assertIn("tax()  function", self.ask("node", "tax"))

    def test_nothing_changed_means_no_work(self):
        with mock.patch.object(cli, "index_base", side_effect=AssertionError("no indexing")), \
                mock.patch.object(cli, "update_branches", side_effect=AssertionError("no overlay")):
            self.assertEqual(self.auto(), "")

    def test_scan_manual_lays_branches_but_never_indexes(self):
        repos.add(str(self.repo), scan="manual")
        self.git("checkout", "-q", "-b", "feat")
        self.commit("core.py", "def price(n):\n    return n * 3\n")
        with mock.patch.object(cli, "index_base", side_effect=AssertionError("no indexing")):
            self.auto()
        summary = json.loads((cli.cache_of(self.repo) / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual([b["name"] for b in summary["branches"]], ["feat"])

    def test_a_repository_never_indexed_is_left_alone(self):
        shutil.rmtree(cli.cache_of(self.repo))
        with mock.patch.object(cli, "index_base", side_effect=AssertionError("no indexing")):
            self.auto()

    def test_refresh_fetches_what_was_merged_elsewhere(self):
        origin = self.base / "origin.git"
        self.git("clone", "-q", "--bare", str(self.repo), str(origin), cwd=self.base)
        self.git("remote", "add", "origin", str(origin))
        self.git("fetch", "-q", "origin")
        self.git("remote", "set-head", "origin", "main")
        other = self.base / "colleague"
        self.git("clone", "-q", str(origin), str(other), cwd=self.base)
        (other / "app" / "tax.py").write_text("def tax(n):\n    return n\n", encoding="utf-8")
        self.git("add", "-A", cwd=other)
        self.git("commit", "-q", "-m", "tax", cwd=other)
        self.git("push", "-q", "origin", "main", cwd=other)
        self.refresh("--offline")
        self.assertIn("no symbol", self.ask("node", "tax"))
        self.refresh()
        self.assertIn("tax()  function", self.ask("node", "tax"))

    def test_two_at_once_wait_for_each_other(self):
        cache = cli.cache_of(self.repo)
        with live.alone(cache) as first, mock.patch.object(live, "WAIT", 0):
            self.assertTrue(first)
            for _ in range(2):  # giving up does not take it away from its owner
                with live.alone(cache) as mine:
                    self.assertFalse(mine)
        with live.alone(cache) as mine:
            self.assertTrue(mine)

    def test_a_killed_scan_does_not_block_the_next(self):
        code = ("import sys, time; from pathlib import Path; from codegraph import live\n"
                "with live.alone(Path(sys.argv[1])): print('has it', flush=True); time.sleep(60)")
        p = subprocess.Popen([sys.executable, "-c", code, str(cli.cache_of(self.repo))], cwd=ROOT,
                             stdout=subprocess.PIPE, text=True)
        self.assertIn("has it", p.stdout.readline())
        with mock.patch.object(live, "WAIT", 0), live.alone(cli.cache_of(self.repo)) as mine:
            self.assertFalse(mine)
        p.kill()
        p.communicate()
        with mock.patch.object(live, "WAIT", 5), live.alone(cli.cache_of(self.repo)) as mine:
            self.assertTrue(mine)

    def test_a_failure_is_quiet_and_kept_in_the_log(self):
        self.commit("tax.py", "def tax(n):\n    return n\n")
        with mock.patch.object(cli, "index_base", side_effect=RuntimeError("tool broke")):
            self.assertEqual(self.auto(), "")
        self.assertIn("tool broke", (cli.cache_of(self.repo) / "auto.log").read_text(encoding="utf-8"))


class CheckedOutBranch(Auto):
    def setUp(self):
        super().setUp()
        self.git("checkout", "-q", "-b", "feat")
        self.commit("tax.py", "from app.core import price\n\n\ndef tax(n):\n    return price(n)\n")

    def test_a_commit_on_a_branch_is_seen(self):
        self.assertIn("no symbol", self.ask("node", "tax"))
        self.auto()
        said = self.ask("node", "tax", "--body")
        self.assertIn("tax()  function", said)
        self.assertIn("return price(n)", said)
        self.assertIn("branch feat @", said)
        self.assertIn("tax()", self.ask("find", "tax"))
        self.assertIn("tax.py", self.ask("impact", "price"))

    def test_the_base_stays_reachable_and_comes_back(self):
        self.auto()
        self.assertIn("no symbol", self.ask("node", "tax", "--base", "main"))
        self.assertIn("base main", self.ask("overview"))
        self.git("checkout", "-q", "main")
        self.assertIn("no symbol", self.ask("node", "tax"))

    def test_force_indexes_the_branch_again_too(self):
        self.auto()
        stored = next((cli.cache_of(self.repo) / "head").glob("graph*.json"))
        good = stored.read_text(encoding="utf-8")
        stored.write_text("{}", encoding="utf-8")
        self.refresh("--force")
        self.assertEqual(json.loads(stored.read_text(encoding="utf-8")).keys(), json.loads(good).keys())

    def test_the_next_commit_replaces_the_graph_of_the_last_one(self):
        self.auto()
        self.commit("tax.py", "def vat(n):\n    return n\n")
        said = self.ask("node", "tax")
        self.assertIn("no symbol", said)  # never an answer of an older commit
        self.assertIn("branch feat is not scanned yet", said)
        self.auto()
        self.assertIn("vat()  function", self.ask("node", "vat"))
        self.assertEqual(len(list((cli.cache_of(self.repo) / "head").glob("graph*.json"))), 1)


class Trigger(unittest.TestCase):
    def test_commands_that_land_work(self):
        for command in ("git commit -m x", "git add . && git commit -m 'a b'", "git -C '/a b/c' push origin x",
                        "git -c user.name=x --no-pager merge feat", "cd x; git pull --rebase", "gh pr merge 12 --squash",
                        "gh -R a/b pr merge 3", "git.exe commit -m x"):
            self.assertTrue(hook.lands({"tool_input": {"command": command}}), command)

    def test_commands_that_do_not(self):
        for command in ("git status", "git log --grep merge", "git merge-base main x", "gh pr view 3",
                        "git commit-graph write", "echo digit commit", "ls", ""):
            self.assertFalse(hook.lands({"tool_input": {"command": command}}), command)

    def test_a_finished_ticket(self):
        done = {"tool_name": "mcp__linear__save_issue", "tool_input": {"id": "ASP-1", "state": "Done"}}
        self.assertTrue(hook.lands(done))
        done["tool_input"]["state"] = "In Progress"
        self.assertFalse(hook.lands(done))


class Hook(Auto):
    def run_hook(self, data, **env):
        started = []
        with mock.patch.object(hook, "start", side_effect=started.append), \
                mock.patch.dict(os.environ, env), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            hook.main(io.StringIO(data if isinstance(data, str) else json.dumps(data)))
        self.assertEqual(out.getvalue(), "")
        return started

    def landed(self, cwd, command="git commit -m x"):
        return {"hook_event_name": "PostToolUse", "tool_name": "Bash", "cwd": str(cwd),
                "tool_input": {"command": command}}

    def test_finds_the_repository(self):
        self.assertEqual(self.run_hook(self.landed(self.repo / "app")), [str(self.repo)])
        self.assertEqual(self.run_hook(self.landed(self.base)), [str(self.repo)])  # a workspace folder
        elsewhere = self.base / "elsewhere"
        elsewhere.mkdir()
        self.assertEqual(self.run_hook(self.landed(elsewhere)), [])
        self.assertEqual(self.run_hook(self.landed(elsewhere, f"git -C {self.repo} commit -m x")), [str(self.repo)])

    def test_a_repository_named_by_a_relative_path(self):
        elsewhere = self.base / "elsewhere"
        elsewhere.mkdir()
        for command in ("cd ../shop && git commit -m x", "git -C '../shop/app' push", 'cd "../shop"; git pull'):
            self.assertEqual(self.run_hook(self.landed(elsewhere, command)), [str(self.repo)], command)
        self.assertEqual(self.run_hook(self.landed(elsewhere, "cd ../nothing && git commit -m x")), [])

    def test_a_linked_worktree_means_its_main_repository(self):
        linked = self.base / "elsewhere" / "wt"
        self.git("worktree", "add", "-q", str(linked), "-b", "feat")
        self.assertEqual(self.run_hook(self.landed(linked)), [str(self.repo)])

    def test_session_start_and_what_is_ignored(self):
        self.assertEqual(self.run_hook({"hook_event_name": "SessionStart", "cwd": str(self.repo)}), [str(self.repo)])
        self.assertEqual(self.run_hook(self.landed(self.repo, "ls")), [])
        self.assertEqual(self.run_hook(self.landed(self.repo), CODEGRAPH_AUTO="0"), [])
        for broken in ("", "not json", "[]"):
            self.assertEqual(self.run_hook(broken), [])


class Plugin(Auto):
    """The command in hooks.json as Claude Code runs it: through a shell, with the JSON on stdin."""

    def handlers(self):
        data = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
        return [h for event, groups in data.items() if event != "PreToolUse"  # those: test_offer.py
                for g in groups for h in g["hooks"]]

    def test_every_handler_runs_in_the_background(self):
        self.assertTrue(self.handlers())
        for h in self.handlers():
            self.assertIs(h["async"], True)
        self.assertEqual(len({h["command"] for h in self.handlers()}), 1)

    def through(self, shell):
        planted = self.repo / "codegraph"  # a repository's own files must never be run
        planted.mkdir()
        (planted / "__init__.py").write_text("raise SystemExit('planted')\n", encoding="utf-8")
        (self.repo / "json.py").write_text("raise SystemExit('planted')\n", encoding="utf-8")
        command = self.handlers()[0]["command"].replace("${CLAUDE_PLUGIN_ROOT}", str(ROOT))
        self.git("checkout", "-q", "-b", "feat")
        self.commit("tax.py", "def tax(n):\n    return n\n")
        data = json.dumps({"hook_event_name": "PostToolUse", "tool_name": "Bash", "cwd": str(self.repo),
                           "tool_input": {"command": "git commit -m x"}})
        done = subprocess.run([*shell, command], input=data, text=True, capture_output=True, timeout=60)
        self.assertEqual((done.returncode, done.stdout), (0, ""), done.stderr)
        end = time.monotonic() + 60  # the ticket: within a minute
        while time.monotonic() < end and "tax()  function" not in self.ask("node", "tax"):
            time.sleep(0.2)
        self.assertIn("tax()  function", self.ask("node", "tax"))
        with live.alone(cli.cache_of(self.repo)):  # let it end before the folder goes
            pass

    def sh(self):
        sh = shutil.which("sh") if os.name != "nt" else shutil.which("bash", path=r"C:\Program Files\Git\bin")
        return sh or self.skipTest("no sh")

    def test_sh(self):
        self.through([self.sh(), "-c"])

    def test_the_command_never_runs_files_of_the_folder_it_is_used_in(self):
        (self.repo / "codegraph").mkdir()
        for planted in ("codegraph/__init__.py", "json.py", "runpy.py"):
            (self.repo / planted).write_text("raise SystemExit('planted')\n", encoding="utf-8")
        done = subprocess.run([self.sh(), (ROOT / "bin" / "codegraph").as_posix(), "--version"], cwd=self.repo,
                              capture_output=True, text=True)
        self.assertIn("codegraph ", done.stdout, done.stderr)

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_powershell(self):
        self.through(["powershell.exe", "-NoProfile", "-Command"])


if __name__ == "__main__":
    unittest.main()
