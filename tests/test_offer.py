"""The symbols of a large file, offered once before Claude reads it whole (codegraph/offer.py)."""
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
from codegraph import offer, repos, tokens
from codegraph.graph import Graph, Node, cached
from tests.test_storage import Base, GIT

ROOT = Path(__file__).resolve().parent.parent
BIG = "".join(f"def f{i}(n):\n    a = n + {i}\n    return a\n\n\n" for i in range(60))  # 300 lines, 180 in symbols


class Large(Base):
    """A registered, scanned repository with a large file, app/big.py."""

    def setUp(self):
        super().setUp()
        self.big = self.repo / "app" / "big.py"
        self.big.write_text(BIG, encoding="utf-8")
        (self.repo / "app" / "two.py").write_text(BIG, encoding="utf-8")
        (self.repo / "notes.md").write_text("a line\n" * 900, encoding="utf-8")
        page = "<style>\n" + "p { margin: 0 }\n" * 400 + "</style>\n<script>\nfunction go() {\n  return 1\n}\n</script>\n"
        (self.repo / "page.html").write_text(page, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "big")
        repos.add(str(self.repo))
        self.refresh()

    def git(self, *args, cwd=None):
        return subprocess.run([*GIT, *args], cwd=cwd or self.repo, check=True, capture_output=True, text=True).stdout

    def hook(self, which, tool, given, session="one", cwd=None):
        event = {"hook_event_name": "PreToolUse", "session_id": session, "cwd": str(cwd or self.repo),
                 "tool_name": tool, "tool_input": given}
        return self.raw(which, json.dumps(event))

    def raw(self, which, text):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            offer.main(which, io.StringIO(text))
        if not out.getvalue():
            return None
        said = json.loads(out.getvalue())["hookSpecificOutput"]
        self.assertEqual((said["hookEventName"], said["permissionDecision"]), ("PreToolUse", "deny"))
        return said["permissionDecisionReason"]

    def read(self, path=None, **more):
        session, cwd = more.pop("session", "one"), more.pop("cwd", None)
        return self.hook("read", "Read", {"file_path": str(path or self.big), **more}, session, cwd)

    def sh(self, command, **more):
        """What the hooks of one command say: one is started per reader, as hooks.json does."""
        said = [self.hook(w, "Bash", {"command": command}, **more) for w in offer.READERS if w in command]
        said = [s for s in said if s]
        self.assertLessEqual(len(said), 1, "one answer per command")
        return said[0] if said else None

    def silent(self, command, **more):
        self.assertIsNone(self.sh(command, **more), command)
        self.assertFalse(offer.store().exists() and list(offer.store().glob("*/*")), command)


class Once(Large):
    def test_each_way_to_read_is_stopped_once(self):
        for n, ask in enumerate((lambda s: self.read(session=s), lambda s: self.sh("cat app/big.py", session=s),
                                 lambda s: self.sh("sed -n '1,300p' app/big.py", session=s),
                                 lambda s: self.sh("head -n 200 app/big.py", session=s),
                                 lambda s: self.sh("tail -200 app/big.py", session=s))):
            said = ask(f"s{n}")
            self.assertIn("app/big.py (", said)
            self.assertIn(" f30() function", said)
            self.assertIn("codegraph node app/big.py:<line> ... --body --repo shop", said)
            self.assertIsNone(ask(f"s{n}"))

    def test_it_is_per_file_and_per_session(self):
        self.assertTrue(self.read())
        self.assertIsNone(self.sh("cat app/big.py"))  # the same file in another way
        self.assertTrue(self.read(session="two"))
        self.assertTrue(self.read(self.repo / "app" / "two.py"))

    def test_one_answer_names_all_the_files(self):
        said = self.sh("cd app && cat big.py core.py; echo ---; sed -n '20,250p' two.py 2>/dev/null")
        self.assertIn("app/big.py (300 lines asked)", said)
        self.assertIn("app/two.py (231 lines asked)", said)
        self.assertNotIn("core.py", said)
        self.assertIn("codegraph node app/big.py:<line> app/two.py:<line> ... --body --repo shop", said)
        self.assertIsNone(self.sh("cat app/big.py app/two.py"))

    def test_only_the_symbols_of_the_piece(self):
        said = self.sh("sed -n '101,300p' app/big.py")
        self.assertIn("  101-103 f20() function", said)
        self.assertNotIn("f19()", said)

    def test_the_command_it_names_works(self):
        line = self.sh("cat app/big.py").split("  1-3 f0() function")[1]
        self.assertTrue(line)
        done = subprocess.run([sys.executable, "-m", "codegraph", "node", "app/big.py:1", "app/big.py:6", "--body",
                               "--repo", "shop"], cwd=self.base, capture_output=True, text=True,
                              env=dict(os.environ, PYTHONPATH=str(ROOT)))
        self.assertIn("a = n + 1", done.stdout, done.stderr)

    def test_a_pattern_and_other_folders(self):
        self.assertIn("app/two.py", self.sh(f'cat "{self.repo.as_posix()}"/app/two.py', cwd=self.base))
        self.assertIn("app/big.py", self.sh("cat app/b*.py"))

    def test_a_linked_worktree_uses_the_graph_of_its_repository(self):
        linked = self.base / "elsewhere"
        self.git("worktree", "add", "-q", str(linked), "-b", "feat")
        self.assertIn("app/big.py", self.read(linked / "app" / "big.py", cwd=linked))
        (linked / "app" / "two.py").write_text(BIG + "x = 1\n", encoding="utf-8")
        self.assertIsNone(self.read(linked / "app" / "two.py", cwd=linked))

    def test_the_graph_of_the_checked_out_branch(self):
        self.git("checkout", "-q", "-b", "feat")
        self.big.write_text(BIG + "\n\ndef late(n):\n    return n\n", encoding="utf-8")
        self.git("commit", "-qam", "late")
        self.assertIsNone(self.read())  # not scanned yet
        self.refresh()
        self.assertIn("late() function", self.read())

    def test_the_answer_counts_as_given(self):
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "one"}):
            said = self.read()
        self.assertEqual(tokens.totals(self.repo)["today"]["given"], tokens.estimate(len(said)))

    def test_old_sessions_are_cleared(self):
        self.read(session="old")
        old = next(offer.store().iterdir())
        past = time.time() - (offer.DAYS + 1) * 86400
        os.utime(old, (past, past))
        self.read(session="new")
        self.assertEqual(len(list(offer.store().iterdir())), 1)
        self.assertFalse(old.exists())

    def test_it_keeps_only_hashes_outside_the_repository(self):
        self.read()
        kept = list(offer.store().rglob("*"))
        self.assertEqual(len(kept), 2)
        for path in kept:
            self.assertRegex(path.name, r"^[0-9a-f]{16}$")
        self.assertEqual(kept[1].stat().st_size if kept[1].is_file() else kept[0].stat().st_size, 0)
        self.assertEqual(self.tracked(), "")


class Silent(Large):
    """Every point of "It stays silent when" in ASP-67."""

    def test_a_small_file_or_a_small_piece(self):
        self.silent("cat app/core.py")
        self.silent("sed -n '1,150p' app/big.py")
        self.silent("head app/big.py")
        self.silent("head -150 app/big.py")
        self.silent("tail -n +200 app/big.py")
        self.assertIsNone(self.read(offset=10, limit=150))
        self.assertTrue(self.read(offset=10, limit=151))

    def test_a_file_without_symbols_or_mostly_something_else(self):
        self.silent("cat notes.md")
        self.silent("cat page.html")  # 400 lines of styles, one function
        self.silent("cat app/nothing.py app")

    def test_a_file_that_differs_from_the_graph(self):
        self.big.write_text(BIG + "x = 1\n", encoding="utf-8")
        self.silent("cat app/big.py")
        self.git("commit", "-qam", "more")  # committed, not scanned
        self.silent("cat app/big.py")
        (self.repo / "app" / "new.py").write_text(BIG, encoding="utf-8")
        self.silent("cat app/new.py")

    def test_a_changed_file_after_a_scan_of_an_older_commit(self):
        self.git("checkout", "-q", "-b", "feat")
        self.big.write_text("x = 1\n" + BIG, encoding="utf-8")
        self.git("commit", "-qam", "shifted")
        self.silent("cat app/big.py")
        self.assertIn("app/two.py", self.sh("cat app/big.py app/two.py"))  # this one is the same

    def test_output_that_does_not_go_to_claude(self):
        for command in ("cat app/big.py | grep f3", "cat app/big.py | head -200", "cat app/big.py > /dev/null",
                        "cat app/big.py &>/dev/null", "cat app/big.py > copy.py", "cat app/big.py >> copy.py",
                        "cat missing.py || cat app/big.py", "x=$(cat app/big.py)", "diff <(cat app/big.py) app/two.py"):
            self.silent(command)

    def test_a_command_that_also_changes_something(self):
        for command in ("cat app/big.py; rm notes.md", "git pull && cat app/big.py", "sed -i '' 's/a/b/' app/big.py",
                        "cat app/big.py; sed -n 'w out' app/two.py", "cat app/big.py; find . -delete",
                        "cat app/big.py; git diff --output=x", "cat app/big.py; sort -o x notes.md",
                        "cat app/big.py; codegraph refresh", "cat app/big.py && python3 -m unittest"):
            self.silent(command)

    def test_a_repository_that_is_not_known(self):
        repos.remove("shop")
        self.silent("cat app/big.py")
        loose = self.base / "loose.py"
        loose.write_text(BIG, encoding="utf-8")
        self.silent(f"cat '{loose.as_posix()}'")

    def test_a_repository_without_a_graph_is_never_scanned(self):
        shutil.rmtree(cli.cache_of(self.repo))
        with mock.patch.object(cli, "index_base", side_effect=AssertionError("no indexing")):
            self.silent("cat app/big.py")
        self.assertFalse(cli.cache_of(self.repo).exists())

    def test_a_command_it_cannot_tell(self):
        for command in ("for f in app/*.py; do cat app/big.py; done", "cat $FILE app/big.py", "cat `ls app/big.py`",
                        "cat app/big.py &", "(cat app/big.py)", "cat <<'EOF'\ncat app/big.py\nEOF", "cat 'app/big.py",
                        "sudo cat app/big.py", "bash -c 'cat app/big.py'", "cd $X; cat app/big.py",
                        "cd nowhere; cat app/big.py", "tail -f app/big.py", "cat --strange app/big.py",
                        "sed -n '/f1/,/f99/p' app/big.py", "sed 5d app/big.py", "echo cat app/big.py",
                        "cat app/big.py; {", ""):
            self.silent(command)

    def test_turned_off(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            offer.command(["--off"])
            self.silent("cat app/big.py")
            offer.command([])
            offer.command(["--on"])
        self.assertIn("is off", out.getvalue())
        with mock.patch.dict(os.environ, {"CODEGRAPH_AUTO": "0"}):
            self.silent("cat app/big.py")
        self.assertTrue(self.sh("cat app/big.py"))


class Broken(Large):
    def test_a_broken_graph(self):
        for text in ("", "{", "[]", '{"nodes": [{}]}', '{"nodes": 3}'):
            for stored in cli.cache_of(self.repo).glob("graph*.json"):
                stored.write_text(text, encoding="utf-8")
            self.silent("cat app/big.py")
            self.assertIsNone(self.read())

    def test_a_broken_stored_file(self):
        offer.store().write_text("not a folder", encoding="utf-8")
        self.assertIsNone(self.read())
        self.assertIsNone(self.sh("cat app/big.py"))

    def test_a_broken_list_of_repositories(self):
        repos.config_file().write_text("{", encoding="utf-8")
        self.silent("cat app/big.py")

    def test_a_broken_event(self):
        for text in ("", "not json", "[]", "{}", '{"tool_name": "Read", "session_id": "x"}',
                     '{"tool_name": "Read", "session_id": "x", "tool_input": {"file_path": 3}}'):
            self.assertIsNone(self.raw("read", text), text)

    def test_a_time_out(self):
        event = json.dumps({"session_id": "x", "tool_name": "Read", "cwd": str(self.repo),
                            "tool_input": {"file_path": str(self.big)}})
        code = ("import time; from codegraph import offer; offer.SECONDS = {}; graph = offer._graph\n"
                "offer._graph = lambda root: (time.sleep({}), graph(root))[1]\noffer.main('read')")
        for limit, slow, stopped in ((0.5, 30, False), (30, 0, True)):
            begin = time.monotonic()
            done = subprocess.run([sys.executable, "-c", code.format(limit, slow)], cwd=ROOT, input=event, text=True,
                                  capture_output=True, timeout=60)
            self.assertEqual((done.returncode, bool(done.stdout)), (0, stopped), done.stderr)
            self.assertLess(time.monotonic() - begin, 25)


class Plugin(Large):
    def handlers(self):
        data = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
        return [(g["matcher"], h) for g in data for h in g["hooks"]]

    def test_a_handler_for_each_reader_with_a_time_limit(self):
        self.assertEqual([(m, h.get("if")) for m, h in self.handlers()],
                         [("Read", None), *(("Bash", f"Bash({w} *)") for w in offer.READERS)])
        for (_, h), which in zip(self.handlers(), ("read", *offer.READERS)):
            self.assertNotIn("async", h)
            self.assertGreater(h["timeout"], offer.SECONDS)
            self.assertEqual(h["command"].count(f'hook.py" {which}'), 3)

    def through(self, shell):
        (self.repo / "json.py").write_text("raise SystemExit('planted')\n", encoding="utf-8")
        event = {"session_id": "x", "tool_name": "Read", "cwd": str(self.repo), "tool_input": {"file_path": str(self.big)}}
        command = self.handlers()[0][1]["command"].replace("${CLAUDE_PLUGIN_ROOT}", str(ROOT))
        for stopped in (True, False):
            done = subprocess.run([*shell, command], input=json.dumps(event), text=True, capture_output=True,
                                  timeout=60, cwd=self.repo)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(bool(done.stdout.strip()), stopped, done.stderr)
            if stopped:
                self.assertIn("app/big.py", json.loads(done.stdout)["hookSpecificOutput"]["permissionDecisionReason"])

    def test_sh(self):
        sh = shutil.which("sh") if os.name != "nt" else shutil.which("bash", path=r"C:\Program Files\Git\bin")
        self.through([sh or self.skipTest("no sh"), "-c"])

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_powershell(self):
        self.through(["powershell.exe", "-NoProfile", "-Command"])


class Sessions(Base):
    """The commands with a reader of two real sessions, on files of the same size with symbols in
    the same places. A heredoc is cut to `...`. `changed` says how much of a stopped file the
    ticket changed in the end: nowhere the whole, so none of them had to be read whole to edit it."""

    def test_which_reads_are_stopped(self):
        stops = []
        for ticket, was in json.loads((ROOT / "tests" / "offer_sessions.json").read_text(encoding="utf-8")).items():
            repo = (self.base / ticket).resolve()
            graph = Graph(ticket, "main")
            for name, file in was["files"].items():
                (repo / name).parent.mkdir(parents=True, exist_ok=True)
                (repo / name).write_text("x\n" * file["lines"], encoding="utf-8")
                for first, last in file["symbols"]:
                    graph.add(Node(f"{name}:{first}:{last}", f"s{first}", "function", "python", name, first, last))
            for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "base"]):
                subprocess.run([*GIT, *args], cwd=repo, check=True, capture_output=True)
            repos.add(str(repo), name=ticket)
            graph.commit = cli.git(repo, "rev-parse", "HEAD")
            cli.cache_of(repo).mkdir(parents=True)
            graph.save(str(cached(cli.cache_of(repo), graph.commit)))
            for row in was["commands"]:
                event = {"session_id": ticket, "cwd": str(self.base), "tool_name": "Bash",
                         "tool_input": {"command": row["command"].replace("/repo", repo.as_posix())}}
                said = [s for s in (offer.answer(event, w) for w in offer.READERS) if s]
                named = [line.split(" (")[0] for s in said for line in s.split("\n") if line.endswith(" lines asked):")]
                self.assertEqual(named, row["stops"], row["command"])
                for name in named:
                    changed, total = row["changed"][name].split(" lines")[0].split(" of ")
                    self.assertLess(int(changed), int(total) / 10)
                stops += named
        self.assertEqual(len(stops), 7)


if __name__ == "__main__":
    unittest.main()
