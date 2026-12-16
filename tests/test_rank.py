"""Which code a ticket is about: rare words count, common ones hardly, tests never."""
import contextlib
import io
import subprocess
import unittest
from unittest import mock

from codegraph import __main__ as cli
from codegraph import prime, query, rank
from tests.test_storage import Base, GIT


class Words(unittest.TestCase):
    def test_names_are_cut_and_forms_meet(self):
        self.assertEqual(rank.parts("refresh_command Graph.loadAll HTMLPage"),
                         ["refresh", "command", "graph", "load", "all", "html", "pag"])
        for forms in (("commit", "commits", "committed", "committing"), ("merge", "merges", "merged", "merging"),
                      ("branch", "branches"), ("file", "files")):
            self.assertEqual(len({rank.stem(f) for f in forms}), 1, [rank.stem(f) for f in forms])

    def test_tests_are_known(self):
        for path in ("tests/test_a.py", "src/a.test.ts", "Nova.Tests/FooTests.cs", "a/fixtures/x.rs", "test_x.py"):
            self.assertTrue(rank.TEST.search(path), path)
        for path in ("app/contest.py", "src/latest.rs", "docs/testing.md"):
            self.assertFalse(rank.TEST.search(path), path)


class Shop(Base):
    def setUp(self):
        super().setUp()
        for name, text in {
            "app/live.py": "def look(repo):\n    # the watcher looks for a moved base\n    return file(repo)\n\n\n"
                           "def file(x):\n    return x\n",
            "app/mail.py": "def send(file):\n    return file\n\n\ndef add(file):\n    return file\n",
            "tests/test_live.py": "def test_watcher():\n    watcher = 'watcher watcher'\n",
            "README.md": "# Shop\n\nInvoices are sent at night.\n"}.items():
            (self.repo / name).parent.mkdir(exist_ok=True)
            (self.repo / name).write_text(text, encoding="utf-8")
        for args in (["add", "-A"], ["commit", "-q", "-m", "more"]):
            subprocess.run([*GIT, *args], cwd=self.repo, check=True, capture_output=True)
        self.refresh("--offline")

    def brief(self, text, *extra):
        with contextlib.redirect_stdout(io.StringIO()) as out, mock.patch("sys.stdin", io.StringIO(text)):
            prime.main(["--repo", str(self.repo), *extra])
        return out.getvalue()


class Brief(Shop):
    def test_finds_by_what_the_code_says(self):
        said = self.brief("Let the watcher wait\n\nAdd a file to the list of files.")
        first = next(line for line in said.splitlines() if line.startswith("- "))
        self.assertIn("look()", first)  # only its comment says watcher
        self.assertIn("app/live.py:1-3", first)
        self.assertNotIn("test_watcher", said)

    def test_a_name_in_the_ticket_comes_first(self):
        said = self.brief("The watcher\n\nChange `send()`, the watcher uses it.")
        self.assertIn("send()", next(line for line in said.splitlines() if line.startswith("- ")))

    def test_files_without_symbols_are_found_by_their_text(self):
        self.assertIn("README.md", self.brief("Send invoices in the morning").split("other files")[1])

    def test_limit_and_nothing_found(self):
        self.assertEqual(sum(line.startswith("- ") for line in self.brief("file", "--symbols", "1").splitlines()), 1)
        self.assertIn("no matching symbols", self.brief("zzz qqq"))


class Several(Shop):
    """The code of the picked functions in one call, instead of whole files."""

    def ask(self, *argv):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            query.run([*argv, "--repo", str(self.repo)], cli.locate)
        return out.getvalue()

    def test_bodies_of_several_symbols_at_once(self):
        said = self.ask("node", "look", "app/mail.py:1", "--body")
        self.assertIn("the watcher looks for a moved base", said)
        self.assertIn("def send(file):", said)
        self.assertNotIn("def add(file):", said)

    def test_one_wrong_name_does_not_hide_the_rest(self):
        said = self.ask("node", "nothere", "look", "--body")
        self.assertIn("no symbol matches `nothere`", said)
        self.assertIn("def look(repo):", said)

    def test_says_when_the_file_changed_since(self):
        self.assertNotIn("changed since", self.ask("node", "look", "--body"))
        path = self.repo / "app" / "live.py"
        path.write_text("import os\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
        self.assertIn("app/live.py changed since: these lines are of", self.ask("node", "look", "--body"))

    def test_a_long_body_is_whole(self):
        long = "def long():\n" + "".join(f"    x{i} = {i}\n" for i in range(150))
        (self.repo / "app" / "long.py").write_text(long, encoding="utf-8")
        for args in (["add", "-A"], ["commit", "-q", "-m", "long"]):
            subprocess.run([*GIT, *args], cwd=self.repo, check=True, capture_output=True)
        self.refresh("--offline")
        self.assertIn("x149 = 149", self.ask("node", "long", "--body"))

    def test_prime_gives_the_command_to_read_on(self):
        self.assertIn("codegraph node app/live.py:1", self.brief("The watcher").split("next:")[1])


if __name__ == "__main__":
    unittest.main()
