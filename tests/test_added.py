"""What a branch adds: its new declarations as nodes of that branch, linked by name."""
import contextlib
import io
import subprocess
import tempfile
import unittest
from pathlib import Path

from codegraph import added, branches, javascript, marteko, python
from codegraph.graph import Graph
from codegraph.query import Q

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
CORE = "def price(n):\n    return n * 2\n\n\ndef total(items):\n    return sum(price(i) for i in items)\n"


def git(cwd, *args):
    return subprocess.run([*GIT, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name) / "shop"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")

    def commit(self, files, message="change"):
        for path, text in files.items():
            (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / path).write_text(text, encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", message)

    def base(self, files):
        self.commit(files, "base")
        g = Graph(repo="shop", base="main")
        for adapter in (python, marteko, javascript):
            adapter.build(g, self.repo, log=lambda _: None, **({"use_lsp": False} if adapter is marteko else {}))
        return g

    def branch(self, files, name="feat", rename=()):
        git(self.repo, "checkout", "-q", "-b", name)
        for old, new in rename:
            git(self.repo, "mv", old, new)
        self.commit(files, name)
        git(self.repo, "checkout", "-q", "main")

    def incoming(self, g, name="feat"):
        return next(b for b in branches.overlay(g, str(self.repo), "main") if b["name"] == name)

    def names(self, b):
        return sorted(n["name"] for n in b["nodes"] if n["kind"] != "file")

    def links(self, b, g):
        name = {**{i: n.name for i, n in g.nodes.items()}, **{n["id"]: n["name"] for n in b["nodes"]}}
        return {(name[s], name[d], k, how) for s, d, k, how in b["edges"] if k != "contains"}


class Added(Case):
    def test_one_new_function_that_calls_an_existing_one(self):
        g = self.base({"app/core.py": CORE})
        before = (set(g.nodes), set(g.edges))
        self.branch({"app/core.py": CORE + "\n\ndef discount(n):\n    return price(n) - 1\n"})
        b = self.incoming(g)
        self.assertEqual(self.names(b), ["discount()"])
        node = next(n for n in b["nodes"] if n["name"] == "discount()")
        self.assertEqual((node["file"], node["line"], node["end"], node["kind"], node["lang"], node["group"]),
                         ("app/core.py", 9, 10, "function", "python", g.nodes["file:app/core.py"].group))
        self.assertEqual(self.links(b, g), {("discount()", "price()", "calls", "name")})
        self.assertIn(["file:app/core.py", node["id"], "contains", "exact"], b["edges"])
        self.assertEqual((set(g.nodes), set(g.edges)), before)  # the base graph stays the base

    def test_an_existing_function_that_calls_the_new_one(self):
        g = self.base({"app/core.py": CORE})
        self.branch({"app/core.py": CORE.replace("sum(", "rounded(") + "\n\ndef rounded(n):\n    return n\n"})
        self.assertEqual(self.links(self.incoming(g), g), {("total()", "rounded()", "calls", "name")})

    def test_a_changed_or_moved_function_is_not_new(self):
        g = self.base({"app/core.py": CORE})
        self.branch({"app/core.py": "X = 1\n\n\n" + CORE.replace("def price(n)", "def price(n, tax=0)")})
        self.assertEqual(self.incoming(g)["nodes"], [])

    def test_a_renamed_file_adds_only_what_is_new_in_it(self):
        g = self.base({"app/core.py": CORE})
        self.branch({"app/prices.py": CORE + "\n\ndef discount(n):\n    return price(n) - 1\n"},
                    rename=[("app/core.py", "app/prices.py")])
        b = self.incoming(g)
        self.assertEqual(self.names(b), ["discount()"])
        self.assertEqual(self.links(b, g), {("discount()", "price()", "calls", "name")})

    def test_a_new_file_gets_a_node_to_hold_its_functions(self):
        g = self.base({"app/core.py": CORE})
        self.branch({"app/extra.py": "from .core import price\n\n\ndef gift(n):\n    return price(n)\n"})
        b = self.incoming(g)
        self.assertEqual([n["file"] for n in b["nodes"] if n["kind"] == "file"], ["app/extra.py"])
        self.assertEqual(self.links(b, g), {("gift()", "price()", "calls", "name")})

    def test_comments_strings_and_ambiguous_names_give_no_links(self):
        g = self.base({"app/core.py": CORE, "app/a.py": "def twin():\n    pass\n", "app/b.py": "def twin():\n    pass\n"})
        self.branch({"app/core.py": CORE + '\n\ndef quiet():\n    """price(1)"""\n    # price(2)\n    return "price(3)", twin()\n'})
        self.assertEqual(self.links(self.incoming(g), g), set())

    def test_a_declaration_is_no_call_of_its_namesake(self):
        g = self.base({"app/core.py": CORE})
        self.branch({"app/core.py": CORE + "\n\nclass Cart:\n    def price(self): return 1\n"})
        self.assertEqual(self.links(self.incoming(g), g), set())

    def test_a_call_into_a_library_is_not_linked(self):
        g = self.base({"app/core.py": "class Cart:\n    def move(self):\n        pass\n"})
        self.branch({"app/extra.py": "import shutil\n\n\ndef tidy():\n    shutil.move(1, 2)\n"})
        self.assertEqual(self.links(self.incoming(g), g), set())

    def test_code_outside_functions_in_a_new_file(self):
        g = self.base({"app/core.py": CORE})
        self.branch({"app/extra.py": "from .core import price\n\nX = price(1)\n\n\ndef gift():\n    pass\n"})
        self.assertEqual(self.links(self.incoming(g), g), {("extra.py", "price()", "calls", "name")})

    def test_code_that_does_not_parse_is_skipped(self):
        g = self.base({"app/core.py": CORE})
        self.branch({"app/core.py": CORE + "\n\ndef broken(:\n"})
        self.assertEqual(self.incoming(g)["nodes"], [])

    def test_two_branches_that_add_the_same_function_stay_apart(self):
        g = self.base({"app/core.py": CORE})
        for name in ("one", "two"):
            self.branch({"app/core.py": CORE + "\n\ndef same():\n    return 1\n"}, name)
        ids = [{n["id"] for n in self.incoming(g, name)["nodes"]} for name in ("one", "two")]
        self.assertFalse(ids[0] & ids[1])

    def test_javascript_and_marteko(self):
        types = "type Pen\n  price: number\n"
        g = self.base({"web/a.js": "function pay() { return 1; }\n", "shop/types.mko": types})
        self.branch({"web/a.js": "function pay() { return 1; }\nconst twice = () => pay() * 2;\n",
                     "shop/types.mko": types + "\npart PenCard\n  pen: Pen\n\npage Home\nshow\n  use PenCard\n"})
        b = self.incoming(g)
        self.assertEqual(self.names(b), ["Home", "PenCard", "twice()"])
        self.assertEqual(self.links(b, g), {("twice()", "pay()", "calls", "name"), ("PenCard", "Pen", "uses", "name"),
                                             ("Home", "PenCard", "uses", "name")})

    def test_the_branch_command_lists_them(self):
        g = self.base({"app/core.py": CORE})
        self.branch({"app/core.py": CORE + "\n\ndef discount(n):\n    return price(n) - 1\n"})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            Q(g, str(self.repo), self.repo, 15).branch("feat", 2)
        self.assertIn("new symbols (1), links by name:\n  app/core.py:9 discount() [function] uses price()\n", out.getvalue())


class Scans(unittest.TestCase):
    """Rust and C# are read by tools in the base; a branch is read from the source, with the same names."""

    def found(self, path, text):
        return [(d.name, d.kind, d.line, d.end) for d in added.read(path, text).decls]

    def test_names_of_rust_analyzer_are_compared_without_generics(self):
        self.assertEqual(added.plain("`View<'a>`.compare()"), "View.compare")
        self.assertEqual(added.short("`View<'a>`.compare()"), "compare")

    def test_rust(self):
        self.assertEqual(self.found("src/a.rs", '''
pub struct Server<'a> { name: &'a str }
pub const MAX: [u8; 2] = [1, 2];
impl<'a, T: Into<String>> Server<'a> {
    pub async fn start(&self) -> Result<(), String> {
        let c = '{'; // fn no() {
        Ok(())
    }
}
impl std::fmt::Display for Server<'_> {
    fn fmt(&self) {}
}
trait Run { fn run(&self); }
macro_rules! each { () => {} }
fn main() { let s = r#"fn "x" {"#; }
'''), [("Server", "type", 2, 2), ("MAX", "const", 3, 3), ("Server.start()", "function", 5, 8),
            ("Server.fmt()", "function", 11, 11), ("Run", "type", 13, 13), ("Run.run()", "function", 13, 13),
            ("each", "macro", 14, 14), ("main()", "function", 15, 15)])

    def test_rust_attributes_nested_comments_and_raw_names(self):
        self.assertEqual(self.found("a.rs", "#[inline] pub fn fast() {}\n/* a /* b */ fn ghost() {} */\nfn r#match() {}\n"),
                         [("fast()", "function", 1, 1), ("match()", "function", 3, 3)])

    def test_csharp(self):
        self.assertEqual(self.found("A.cs", '''namespace Shop;
public sealed class Cart : ICart
{
    public Cart(int n) { Use(n); }
    public async Task<List<int>> Load(string s = "{")
    {
        if (s == null) { return Load(s); }
        return new List<int>();
    }
    int Twice(int n) => n * 2;
    Table<Line> Lines => Set<Line>();
    enum Kind { A, B }
}
public record Line(int Id);
interface ICart { Task Save(); }
'''), [("Cart", "class", 2, 13), ("Cart.Cart()", "function", 4, 4), ("Cart.Load()", "function", 5, 9),
            ("Cart.Twice()", "function", 10, 10), ("Cart.Kind", "type", 12, 12), ("Line", "type", 14, 14),
            ("ICart", "type", 15, 15), ("ICart.Save()", "function", 15, 15)])


if __name__ == "__main__":
    unittest.main()
