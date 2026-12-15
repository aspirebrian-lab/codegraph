"""C#, TypeScript and Python through SCIP (ASP-53 part B).

tests/fixtures/scip holds small sources (as .txt, so codegraph does not index them as its own)
and what scip-dotnet 0.2.16, scip-typescript 0.5.2 and scip-python 0.6.8 wrote for them."""
import re
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from codegraph import __main__ as cli, branches, export, files, indexers, javascript, loads, python, setup, workflow
from codegraph.graph import Graph

FIXTURES = Path(__file__).parent / "fixtures" / "scip"
SOURCES = {
    "csharp": {"Shop/Cart.cs": "Cart.cs", "Shop/Cart.Total.cs": "Cart.Total.cs"},
    "typescript": {"src/cart.ts": "cart.ts", "src/price.ts": "price.ts"},
    "python": {"app/core.py": "core.py", "app/main.py": "main.py"},
    "csharp-odd": {"src/Lib/Odd.cs": "Odd.cs"},
    "typescript-odd": {"src/parse.ts": "parse.ts"},
}
EXTRA = {
    "csharp": {"Shop/Shop.csproj": "<Project/>\n", "Shop.slnx": '<Solution><Project Path="Shop/Shop.csproj" /></Solution>\n'},
    "typescript": {"tsconfig.json": "{}\n", "package.json": "{}\n",
                   "index.html": "<script>\nfunction start() { make(); }\n</script>\n"},
    "python": {"app/__init__.py": ""},
    "csharp-odd": {"src/Lib/Shop.Lib.csproj": "<Project/>\n", "data/prices.json": "{}\n"},
    "typescript-odd": {"tsconfig.json": "{}\n", "src/page.html": "<p>hi</p>\n"},
}


def quiet(*_):
    pass


def git(repo, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=repo, check=True,
                          capture_output=True, text=True).stdout


def make_repo(tmp, lang, crlf=False) -> Path:
    repo = Path(tmp).resolve() / "repo"
    tree = {rel: (FIXTURES / (src + ".txt")).read_text(encoding="utf-8") for rel, src in SOURCES[lang].items()}
    for rel, text in {**tree, **EXTRA[lang]}.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_bytes((text.replace("\n", "\r\n") if crlf else text).encode("utf-8"))
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "init")
    return repo


def fake_run(lang, printed=""):
    """An indexer that writes the stored index."""
    def run(cmd, repo, out, _lang, log):
        out.write_bytes((FIXTURES / (lang + ".scip")).read_bytes())
        return printed
    return run


def build(repo, lang, tmp, printed="", log=quiet) -> Graph:
    g = Graph("demo", "main", "x")
    with mock.patch.object(indexers, "_run", fake_run(lang, printed)), \
            mock.patch.object(indexers, "find", lambda tool: tool):
        if lang == "python":
            python.build(g, repo, log=quiet)
            indexers.python_links(g, repo, Path(tmp), log=log)
        else:
            assert getattr(indexers, lang.split("-")[0])(g, repo, Path(tmp), log=log)
    javascript.build(g, repo, log=quiet)
    files.build(g, repo, log=quiet)
    loads.link(g, repo, log=quiet)
    return g


class Base(unittest.TestCase):
    lang = None

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = make_repo(self.tmp.name, self.lang)
        self.g = build(self.repo, self.lang, self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def spans(self, g=None):
        return {i: (n.name, n.kind, n.line, n.end) for i, n in (g or self.g).nodes.items() if n.line}


class CSharp(Base):
    lang = "csharp"
    A, B = "cs:Shop/Cart.cs:", "cs:Shop/Cart.Total.cs:"

    def test_names_kinds_and_bodies(self):
        s = self.spans()
        self.assertEqual(s[self.A + "IPriced"], ("IPriced", "type", 6, 9))
        self.assertEqual(s[self.A + "IPriced.Price"], ("IPriced.Price()", "function", 8, 8))
        self.assertEqual(s[self.A + "Item.Price"], ("Item.Price()", "function", 15, 19))  # braces and quotes in strings
        self.assertEqual(s[self.A + "Cart.Count"], ("Cart.Count", "field", 25, 25))
        self.assertEqual(s[self.A + "Cart.Cart"], ("Cart.Cart()", "function", 27, 30))
        self.assertEqual(s[self.A + "Cart.Add"], ("Cart.Add()", "function", 32, 36))      # with its attribute
        self.assertEqual(s[self.A + "Cart.Add+1"], ("Cart.Add()", "function", 38, 39))    # an overload, `=>`
        self.assertEqual(s[self.A + "Cart"][:2], ("Cart", "class"))
        self.assertEqual(self.g.nodes["file:Shop/Cart.cs"].group, "Shop")  # the project

    def test_a_partial_class_is_a_node_in_each_file(self):
        self.assertEqual(self.spans()[self.A + "Cart"][2:], (22, 40))
        self.assertEqual(self.spans()[self.B + "Cart"][2:], (3, 19))
        self.assertIn((self.B + "Cart", self.B + "Cart.Total", "contains", "exact"), self.g.edges)
        for part in (self.A, self.B):
            self.assertIn((self.B + "Cart.Make", part + "Cart", "uses", "exact"), self.g.edges)

    def test_links(self):
        e = self.g.edges
        self.assertIn((self.B + "Cart.Total", self.A + "IPriced.Price", "calls", "exact"), e)
        self.assertIn((self.A + "IPriced.Price", self.A + "Item.Price", "calls", "exact"), e)  # its implementation
        self.assertIn((self.A + "Cart.Add+1", self.A + "Cart.Add", "calls", "exact"), e)
        self.assertIn((self.B + "Cart.Make", self.A + "Cart.Cart", "calls", "exact"), e)       # new Cart()
        self.assertIn((self.A + "Item.Price", self.A + "Item", "uses", "exact"), e)            # Cost, in its header
        self.assertNotIn((self.A + "Cart.Add", self.A + "Cart", "uses", "exact"), e)           # only a parameter

    def test_a_change_behind_an_interface_reaches_its_callers(self):
        git(self.repo, "checkout", "-q", "-b", "cheaper")
        p = self.repo / "Shop/Cart.cs"
        p.write_text(p.read_text(encoding="utf-8").replace("Cost * count", "Cost * count / 2"), encoding="utf-8")
        git(self.repo, "commit", "-qam", "cheaper")
        b = branches.overlay(self.g, str(self.repo), "main")[0]
        self.assertIn(self.A + "Item.Price", b["changed"])
        self.assertEqual(b["impact"][self.B + "Cart.Total"], 2)

    def test_windows_line_ends(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp, "csharp", crlf=True)
            self.assertEqual(self.spans(build(repo, "csharp", tmp)), self.spans())

    def test_round_trip(self):
        export.write(self.g, self.repo)
        back = export.read(self.repo)[0]
        self.assertEqual((set(self.g.nodes), self.g.edges), (set(back.nodes), back.edges))

    def test_a_project_that_does_not_load_is_a_note(self):
        lines = []
        build(self.repo, "csharp", self.tmp.name, log=lines.append,
              printed="fail: Msbuild failed when processing the file '/x/Shop.Desktop/Shop.Desktop.csproj' with message: no")
        self.assertIn("  csharp: Shop.Desktop loaded with errors on this machine; links in it can be missing", lines)

    def test_which_solution(self):
        (self.repo / "All.sln").write_text('Project("{X}") = "a", "Shop\\Shop.csproj", "{1}"\n'
                                           'Project("{X}") = "b", "B\\B.csproj", "{2}"\n', encoding="utf-8")
        (self.repo / "tests/fixtures").mkdir(parents=True)
        (self.repo / "tests/fixtures/Demo.csproj").write_text("<Project/>", encoding="utf-8")
        git(self.repo, "add", ".")
        self.assertEqual(indexers.csharp_projects(self.repo), ["All.sln"])
        git(self.repo, "rm", "-qf", "All.sln", "Shop.slnx")
        self.assertEqual(indexers.csharp_projects(self.repo), ["Shop/Shop.csproj"])


class CSharpOdd(Base):
    lang = "csharp-odd"
    P = "cs:src/Lib/Odd.cs:"

    def test_kinds_ends_and_attributes(self):
        s = self.spans()
        self.assertEqual(s[self.P + "IShape"][1], "type")                       # `where T : class` is no class
        self.assertEqual(s[self.P + "Square.Changed"], ("Square.Changed", "field", 10, 10))
        self.assertEqual(s[self.P + "Square.Custom"], ("Square.Custom", "field", 11, 15))
        self.assertEqual(s[self.P + "Square.Old"], ("Square.Old()", "function", 16, 23))  # attribute over 3 lines
        self.assertEqual([s[self.P + "Color." + c][2:] for c in ("Red", "Green", "Blue")], [(38, 38), (39, 39), (40, 40)])
        self.assertEqual(self.g.nodes["file:src/Lib/Odd.cs"].group, "Shop.Lib")  # the project, not the top folder

    def test_a_generic_type_next_to_one_of_the_same_name(self):
        s = self.spans()
        self.assertEqual(s[self.P + "Result"][2:], (25, 28))
        self.assertEqual(s[self.P + "Result`1"][2:], (29, 35))
        self.assertEqual(s[self.P + "Result.Make"][2:], (27, 27))
        self.assertEqual(s[self.P + "Result`1.Make"][2:], (31, 34))
        self.assertIn((self.P + "Result`1", self.P + "Result`1.Make", "contains", "exact"), self.g.edges)

    def test_a_property_behind_an_interface_and_a_named_file(self):
        self.assertIn((self.P + "IShape.Sides", self.P + "Square.Sides", "uses", "exact"), self.g.edges)
        self.assertIn((self.P + "Reader.Read", "file:data/prices.json", "uses", "name"), self.g.edges)

    def test_a_big_enum_stays_fast(self):
        code = "enum E {" + ", ".join(f"M{i} = {i}" for i in range(20000)) + "}"
        pairs, start = javascript._pairs(code), time.perf_counter()
        for m in re.finditer(r"M\d+", code):
            indexers.csharp_end(code, m.end(), ",", pairs)
        self.assertLess(time.perf_counter() - start, 5)


class TypeScriptOdd(Base):
    lang = "typescript-odd"

    def test_overloads_merged_interfaces_and_a_named_file(self):
        s, p = self.spans(), "js:src/parse.ts:"
        self.assertEqual(s[p + "parse"], ("parse()", "function", 1, 6))
        self.assertIn((p + "parse", p + "helper", "calls", "exact"), self.g.edges)
        self.assertEqual((s[p + "Opts"][2:], s[p + "Opts~2"][2:]), ((7, 7), (8, 8)))
        self.assertIn((p + "helper", "file:src/page.html", "uses", "name"), self.g.edges)


class CSharpSource(unittest.TestCase):
    def test_strings_and_comments_are_blanked(self):
        for text in ('"a{\\""', '@"c:\\"', '@"a""{"', '$"{x} {{ {(a ? "}" : "{")}"', '"""\n { "quoted" }\n"""',
                     "'{'", "'\\''", "'\\u007b'", "// it's {", "/* { */", '""', '$@"{a}""{{"', '$"""{{{x}"""'):
            code = indexers.blank_csharp(text + "\nEND{")
            self.assertEqual(code.split(), ["END{"], text)
            self.assertEqual(code.count("\n"), (text + "\nEND{").count("\n"))


class TypeScript(Base):
    lang = "typescript"

    def test_names_kinds_and_bodies(self):
        s, c = self.spans(), "js:src/cart.ts:"
        self.assertEqual(s[c + "Cart"], ("Cart", "class", 3, 18))
        self.assertEqual(s[c + "Cart.items"], ("Cart.items", "field", 4, 4))
        self.assertEqual(s[c + "Cart.constructor"], ("Cart.constructor()", "function", 5, 7))
        self.assertEqual(s[c + "Cart.add"], ("Cart.add()", "function", 8, 10))
        self.assertEqual(s[c + "Cart.remove"], ("Cart.remove()", "function", 11, 13))
        self.assertEqual(s[c + "make"], ("make()", "function", 20, 24))
        self.assertEqual(s["js:src/price.ts:Priced"], ("Priced", "type", 1, 1))
        self.assertEqual(self.g.nodes["file:src/cart.ts"].lang, "typescript")

    def test_links(self):
        e, c = self.g.edges, "js:src/cart.ts:"
        self.assertIn((c + "Cart.total", "js:src/price.ts:price", "calls", "exact"), e)
        self.assertIn((c + "make", c + "Cart.add", "calls", "exact"), e)          # c.add(): by type, not by name
        self.assertIn((c + "make", c + "Cart.constructor", "calls", "exact"), e)
        self.assertIn(("file:src/cart.ts", "file:src/price.ts", "uses", "exact"), e)
        self.assertIn(("js:index.html:start", c + "make", "calls", "name"), e)    # a page that calls it

    def test_the_same_ids_by_name(self):
        g = Graph()
        javascript.build(g, self.repo, log=quiet)
        for i in ("Cart", "Cart.add", "Cart.total", "make"):
            self.assertIn("js:src/cart.ts:" + i, g.nodes)


class Python(Base):
    lang = "python"

    def test_adds_what_the_syntax_tree_cannot_know(self):
        e = self.g.edges
        self.assertIn(("py:app/main.py:all_of", "py:app/core.py:Cart.add", "calls", "exact"), e)
        pairs = [x[:3] for x in e]
        self.assertEqual(len(pairs), len(set(pairs)))  # never the same link exact and by name
        alone = Graph()
        python.build(alone, self.repo, log=quiet)
        self.assertEqual({i for i in alone.nodes}, {i for i, n in self.g.nodes.items() if n.lang == "python"})


class Setup(unittest.TestCase):
    def test_coverage_tools_and_workflow(self):
        for lang, tool, covers in (("csharp", "scip-dotnet", "csharp (scip-dotnet)"),
                                   ("typescript", "scip-typescript", "typescript (scip-typescript)"),
                                   ("python", "scip-python", "python (ast, scip-python)")):
            with tempfile.TemporaryDirectory() as tmp:
                repo = make_repo(tmp, lang)
                with mock.patch.object(indexers, "find", lambda t: t):
                    self.assertIn(covers, files.coverage(repo))
                with mock.patch.object(indexers, "find", lambda t: None):
                    t = next(t for t in setup.tools(repo, setup.languages(repo)) if t["name"] == tool)
                    self.assertEqual((t["ok"], t["optional"]), (False, lang != "csharp"))
                    self.assertNotIn(covers, files.coverage(repo))
                self.assertIn(tool, workflow.text(repo))


class SharedGraph(Base):
    lang = "python"

    def test_without_the_tool_the_exact_links_of_the_status_file_stay(self):
        g = Graph()
        with mock.patch.object(indexers, "find", lambda t: None):
            python.build(g, self.repo, log=quiet)
            self.assertFalse(indexers.python_links(g, self.repo, Path(self.tmp.name), log=quiet))
        cli.use_shipped(g, self.g, "python", [])
        links = lambda x: {e for e in x.edges if x.nodes[e[0]].lang == "python"}
        self.assertEqual(links(g), links(self.g))


class Missing(unittest.TestCase):
    def test_one_line_how_to_install_it(self):
        for lang, tool in (("csharp", "scip-dotnet"), ("typescript", "scip-typescript")):
            with tempfile.TemporaryDirectory() as tmp, mock.patch.object(indexers, "find", lambda t: None):
                lines, g = [], Graph()
                repo = make_repo(tmp, lang)
                self.assertFalse(getattr(indexers, lang)(g, repo, Path(tmp), log=lines.append))
                self.assertEqual(len(lines), 1)
                self.assertIn(f"{tool} not found ({indexers.INSTALL[tool]})", lines[0])
                javascript.build(g, repo, log=quiet)
                files.build(g, repo, log=quiet)
            self.assertIn("file:" + next(iter(SOURCES[lang])), g.nodes)  # still a file, or by name

    def test_a_tool_that_crashes_does_not_stop_the_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            lines = []
            out = indexers._run([cli.sys.executable, "-c", "print('boom'); raise SystemExit(1)"], Path(tmp),
                                Path(tmp) / "x.scip", "csharp", lines.append)
            half = Path(tmp) / "half.scip"
            code = f"open({str(half)!r}, 'wb').write(b'\\x12\\xff'); raise SystemExit(134)"
            self.assertIsNone(indexers._run([cli.sys.executable, "-c", code], Path(tmp), half, "csharp", quiet))
            self.assertIsNone(indexers._read(half, "csharp", quiet))  # and a damaged index is no crash
        self.assertIsNone(out)
        self.assertIn("failed (boom); skipped", lines[0])


if __name__ == "__main__":
    unittest.main()
