"""Reading a coverage report: lcov and Cobertura, its paths, and the lines per symbol."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from codegraph import report
from codegraph.graph import Node
from tests.test_added import Case, git

CORE = """def price(n):
    if n < 0:
        n = 0

        n = n + 0
    return n * 2


def never(n):
    return n


LIMIT = 3
"""
HITS = {"app/core.py": {1: 1, 2: 4, 3: 0, 5: 0, 6: 4, 9: 1, 10: 0}, "app/__init__.py": {}}


def lcov(files):
    out = ["TN:"]
    for path, lines in files.items():
        out += [f"SF:{path}", *(f"DA:{n},{h}" for n, h in lines.items()),
                f"LF:{len(lines)}", f"LH:{sum(h > 0 for h in lines.values())}", "end_of_record"]
    return "\n".join(out) + "\n"


def cobertura(files, *sources):
    classes = "".join(
        f'<class name="x" filename="{path}" line-rate="0.5"><methods/><lines>'
        + "".join(f'<line number="{n}" hits="{h}"/>' for n, h in lines.items()) + "</lines></class>"
        for path, lines in files.items())
    return ('<?xml version="1.0" ?>\n'
            '<!DOCTYPE coverage SYSTEM "http://cobertura.sourceforge.net/xml/coverage-04.dtd">\n'
            '<coverage version="7.4" line-rate="0.5"><sources>' + "".join(f"<source>{s}</source>" for s in sources)
            + f'</sources><packages><package name="app"><classes>{classes}</classes></package></packages></coverage>')


class Files(unittest.TestCase):
    def read(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "report"
            path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
            return report.read(path)


class PerSymbol(Case, Files):
    def test_lcov_and_cobertura_give_the_same_per_symbol(self):
        g = self.base({"app/__init__.py": "", "app/core.py": CORE})
        known = {n.file for n in g.nodes.values()}
        one, lost = report.match(self.read(lcov(HITS)), self.repo, known)
        self.assertEqual(lost, [])
        inside = {p[4:]: lines for p, lines in HITS.items()}  # coverage.py: paths start at the source
        two, lost = report.match(self.read(cobertura(inside, self.repo / "app")), self.repo, known)
        self.assertEqual(lost, [])
        self.assertEqual(one, two)
        self.assertEqual({i: report.of_symbol(n, one) for i, n in g.nodes.items()},
                         {i: report.of_symbol(n, two) for i, n in g.nodes.items()})
        by_name = {n.name: str(report.of_symbol(n, one)) for n in g.nodes.values() if n.kind == "function"}
        self.assertEqual(by_name, {"price()": "coverage 60%, never ran: 3-5", "never()": "coverage 50%, never ran: 10"})


class Symbol(unittest.TestCase):
    def of(self, lines, first=1, last=300, kind="function"):
        return report.of_symbol(Node("x", "x()", kind, "python", "a.py", first, last), {"a.py": lines})

    def test_no_line_in_the_report_is_no_data_and_not_zero(self):
        self.assertIsNone(self.of({}))
        self.assertIsNone(self.of({1: 1, 9: 0}, 3, 5))
        self.assertIsNone(report.of_symbol(Node("x", "x()", "function", "python", "b.py", 1, 5), {"a.py": {1: 1}}))
        self.assertEqual(str(self.of({3: 0})), "coverage 0%, never ran: 3")

    def test_only_its_own_lines_and_a_line_that_ran_splits_the_range(self):
        self.assertEqual(self.of({1: 0, 2: 0, 4: 0, 5: 1, 6: 0, 9: 0}, 2, 8), report.Lines(1, 4, [(2, 4), (6, 6)]))

    def test_a_file_has_all_its_lines(self):
        self.assertEqual(self.of({1: 1, 2: 0}, 0, 0, "file"), report.Lines(1, 2, [(2, 2)]))

    def test_rounding_never_says_all_or_none_when_it_is_not(self):
        self.assertEqual(self.of({n: n > 1 for n in range(1, 301)}).percent, 99)
        self.assertEqual(self.of({n: n == 1 for n in range(1, 301)}).percent, 1)
        self.assertEqual(str(self.of({1: 2})), "coverage 100%")


class Formats(Files):
    def test_a_line_that_ran_in_one_of_the_records_ran(self):
        text = "SF:a.py\nDA:1,0\nDA:2,0\nend_of_record\nSF:a.py\nDA:1,3,checksum\nDA:2,0\nend_of_record\n"
        self.assertEqual(self.read(text).files, {"a.py": {1: 3, 2: 0}})
        text = cobertura({"a.py": {1: 0}}).replace("<methods/>", '<methods><method><lines>'
                                                   '<line number="1" hits="2"/></lines></method></methods>')
        self.assertEqual(self.read(text).files, {"a.py": {1: 2}})

    def test_windows_line_ends_byte_order_mark_and_backslashes(self):
        text = b"\xef\xbb\xbf" + lcov({"app\\a.py": {1: 1}}).replace("\n", "\r\n").encode()
        self.assertEqual(self.read(text).files, {"app/a.py": {1: 1}})
        self.assertEqual(self.read(b"\xef\xbb\xbf" + cobertura({"a.py": {1: 1}}).encode()).files, {"a.py": {1: 1}})

    def test_something_else_is_refused(self):
        clover = '<coverage><project><file name="a.py"/></project></coverage>'
        for text in ("", "hello", "<html></html>", "<coverage", clover, "SF:a.py\nDA:x,1\n", "SF:a.py\nDA:1\n",
                     cobertura({"a.py": {1: "x"}})):
            with self.subTest(text), self.assertRaises(ValueError):
                self.read(text)


class Paths(unittest.TestCase):
    KNOWN = {"app/core.py", "app/util.py", "setup.py", "README.md"}

    def match(self, *paths, sources=(), known=KNOWN, repo="/work/shop"):
        found, lost = report.match(report.Report({p: {1: 1} for p in paths}, list(sources)), repo, known)
        return sorted(found), lost

    def test_as_in_the_repository(self):
        self.assertEqual(self.match("app/core.py", "setup.py"), (["app/core.py", "setup.py"], []))

    def test_absolute_here_and_on_another_computer(self):
        for root in ("/work/shop", "/home/runner/work/shop", "D:/a/shop"):
            with self.subTest(root):
                self.assertEqual(self.match(root + "/app/core.py", root + "/setup.py"), (["app/core.py", "setup.py"], []))

    def test_from_a_folder_in_the_repository(self):
        self.assertEqual(self.match("core.py", "util.py"), (["app/core.py", "app/util.py"], []))

    def test_both_folders_differ(self):
        self.assertEqual(self.match("/srv/core.py", "/srv/util.py"), (["app/core.py", "app/util.py"], []))
        self.assertEqual(self.match("/srv/core.py"), ([], ["/srv/core.py"]))  # one name is too little

    def test_more_than_one_source(self):
        known = {"a/one.py", "b/two.py"}
        self.assertEqual(self.match("one.py", "two.py", sources=["/ci/a", "/ci/b"], known=known), (["a/one.py", "b/two.py"], []))

    def test_a_file_of_a_library_is_named_and_not_taken_for_ours(self):
        library = "/usr/lib/python3/yaml/setup.py"
        for root in ("/work/shop", "/ci/shop"):
            with self.subTest(root):
                self.assertEqual(self.match(root + "/app/core.py", root + "/app/util.py", library),
                                 (["app/core.py", "app/util.py"], [library]))

    def test_a_name_that_fits_two_files_is_named(self):
        self.assertEqual(self.match("core.py", known={"a/core.py", "b/core.py"}), ([], ["core.py"]))
        self.assertEqual(self.match("gone.py"), ([], ["gone.py"]))


class Command(Case):
    """`codegraph coverage` and then `codegraph node`, as a user runs them."""
    def setUp(self):
        super().setUp()
        self.commit({"app/__init__.py": "", "app/core.py": CORE, "app/other.py": "def other():\n    return 1\n"}, "base")
        self.ok("--base", "main")

    def run_cli(self, *args):
        tmp = Path(self.tmp.name)
        env = dict(os.environ, CODEGRAPH_CACHE=str(tmp / "cache"), CODEGRAPH_HOME=str(tmp / "home"),
                   CODEGRAPH_CONFIG=str(tmp / "repos.json"), PYTHONPATH=str(Path(__file__).resolve().parent.parent))
        return subprocess.run([sys.executable, "-m", "codegraph", *args], cwd=self.repo, env=env,
                              capture_output=True, text=True, encoding="utf-8")

    def ok(self, *args):
        done = self.run_cli(*args)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def report(self, files, text=lcov):
        path = Path(self.tmp.name) / "report"  # outside the repository
        path.write_text(text(files), encoding="utf-8")
        return str(path)

    def test_node_shows_it_and_nothing_is_written_in_the_repository(self):
        self.assertNotIn("coverage", self.ok("node", "price"))  # as before when there is no report
        for text in (lcov, cobertura):
            with self.subTest(text.__name__):
                out = self.ok("coverage", self.report(HITS, text))
                self.assertIn("coverage kept of 2 files: 4 of 7 lines ran", out)
                self.assertIn("\ncoverage 60%, never ran: 3-5\n", self.ok("node", "price"))
        self.assertIn("\nno coverage data\n", self.ok("node", "other"))
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")

    def test_a_file_that_changed_since_is_out_of_date_and_another_is_not(self):
        self.ok("coverage", self.report({**HITS, "app/other.py": {1: 1, 2: 0}}))
        self.commit({"app/core.py": "# new\n" + CORE})
        self.ok("--base", "main")
        node = self.ok("node", "price")
        self.assertIn("coverage out of date: app/core.py", node)
        self.assertNotIn("%", node)
        self.assertIn("coverage 50%, never ran: 2", self.ok("node", "other"))

    def test_measured_before_the_commit(self):
        (self.repo / "app/core.py").write_text("# new\n" + CORE, encoding="utf-8")
        self.ok("coverage", self.report({"app/core.py": {n + 1: h for n, h in HITS["app/core.py"].items()}}))
        self.assertIn("out of date", self.ok("node", "price"))  # the graph is still of the code before
        git(self.repo, "commit", "-q", "-am", "new")
        self.ok("--base", "main")
        self.assertIn("coverage 60%, never ran: 4-6", self.ok("node", "price"))

    def test_the_report_of_another_commit(self):
        old = git(self.repo, "rev-parse", "HEAD").strip()
        self.commit({"app/core.py": "# new\n" + CORE})
        self.ok("--base", "main")
        self.ok("coverage", self.report(HITS), "--commit", old)
        self.assertIn("out of date", self.ok("node", "price"))
        self.assertIn("no commit `nope`", self.run_cli("coverage", self.report(HITS), "--commit", "nope").stderr)

    def test_a_path_without_a_place_is_named(self):
        self.assertIn("\n  lib/gone.py\n", self.ok("coverage", self.report({**HITS, "lib/gone.py": {1: 1}})))
        done = self.run_cli("coverage", self.report({"lib/gone.py": {1: 1}}))
        self.assertEqual(done.returncode, 1)
        self.assertIn("lib/gone.py", done.stdout)
        self.assertIn("nothing kept", done.stderr)
        self.assertIn("coverage 60%", self.ok("node", "price"))  # the one before is still there

    def test_of_a_branch_least_covered_first(self):
        # `price` only moves, `never` changes, `half` and `unseen` are new, the test is no code to cover.
        core = "# moved\n" + CORE.replace("def never(n):\n    return n", "def never(n):\n    n += 1\n    return n")
        core += "\n\ndef half(n):\n    if n:\n        return 1\n    return 2\n"
        self.branch({"app/core.py": core, "app/new.py": "def unseen():\n    return 1\n",
                     "tests/test_core.py": "def test_half():\n    assert True\n"})
        self.assertIn("no coverage report yet", self.run_cli("coverage", "--branch", "feat").stderr)
        at = core.split("\n").index
        never, half = at("def never(n):") + 1, at("def half(n):") + 1
        path = self.report({"app/core.py": {2: 1, 3: 1, never: 1, never + 1: 0, never + 2: 0,
                                            half: 1, half + 1: 1, half + 2: 1, half + 3: 0}})
        self.ok("coverage", path, "--commit", "feat")
        self.assertEqual(self.ok("coverage", "--branch", "feat").splitlines(), [
            "feat: 2 of 3 changed symbols have coverage, least covered first",
            f"  app/core.py:{never}  never()  coverage 33%, never ran: {never + 1}-{never + 2}",
            f"  app/core.py:{half}  half()  coverage 75%, never ran: {half + 3}",
            "  app/new.py:1  unseen()  no coverage data"])
        self.assertIn("... 2 more (--limit)", self.ok("coverage", "--branch", "feat", "--limit", "1"))
        self.assertIn("out of date", self.ok("node", "never"))  # main has another app/core.py
        # A report of main says nothing on the lines of the branch. Both in one go.
        out = self.ok("coverage", self.report(HITS), "--branch", "feat")
        self.assertIn("coverage kept of 2 files", out)
        self.assertIn("0 of 3 changed symbols have coverage", out)
        self.assertIn("never()  coverage out of date: app/core.py", out)
        self.assertNotIn("%", out)

    def test_a_branch_that_cannot_be_read_or_is_not_there(self):
        self.branch({"app/core.py": CORE.replace("    return n\n", "    return (n\n")})
        self.ok("coverage", self.report(HITS), "--commit", "feat")
        out = self.ok("coverage", "--branch", "feat")
        self.assertIn("never()  coverage unknown: app/core.py on the branch cannot be read", out)
        self.assertIn("branches ahead of main: feat", self.ok("coverage", "--branch", "nope"))

    def page(self):
        html = next((Path(self.tmp.name) / "cache").glob("*/index.html")).read_text(encoding="utf-8")
        return json.loads(html.split('<script id="data" type="application/json">', 1)[1].split("</script>", 1)[0])

    def test_the_page_has_it_only_when_there_is_a_report(self):
        # On the branch one file changes, one is new: the report is of the branch.
        self.branch({"app/core.py": CORE + "\n\ndef late():\n    return 1\n", "app/new.py": "def fresh():\n    return 1\n"})
        self.ok("--base", "main")
        self.assertNotIn("coverage", self.page())
        line = CORE.count("\n") + 3
        path = self.report({"app/core.py": {**HITS["app/core.py"], line: 1, line + 1: 0}, "app/other.py": {1: 1, 2: 1}})
        self.ok("coverage", path, "--commit", "feat")  # writes the page again
        got = self.page()["coverage"]
        self.assertEqual(got["nodes"]["py:app/other.py:other"], [100, ""])
        self.assertEqual(got["nodes"]["file:app/other.py"], [100, ""])
        self.assertIsNone(got["nodes"]["py:app/core.py:price"])  # main has another app/core.py
        self.assertNotIn("file:app/__init__.py", got["nodes"])   # not in the report
        self.assertEqual(list(got["branches"]["feat"].values()), [[50, str(line + 1)]])  # late(); fresh() has no data
        self.ok("--base", "main")  # and it is still there after a new build
        self.assertEqual(self.page()["coverage"], got)

    def test_arguments_that_do_not_go_together(self):
        for args in ((), ("--commit", "main"), ("--commit", "main", "--branch", "x"), ("r.info", "--base", "main")):
            with self.subTest(args):
                self.assertEqual(self.run_cli("coverage", *args).returncode, 2)

    def test_no_report(self):
        for path in ("gone.info", "app/core.py"):
            done = self.run_cli("coverage", path)
            self.assertEqual(done.returncode, 1)
            self.assertTrue(done.stderr.startswith(path + ": "), done.stderr)
            self.assertNotIn("Traceback", done.stderr)


if __name__ == "__main__":
    unittest.main()
