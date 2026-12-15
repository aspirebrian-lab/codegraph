"""Every file counts (ASP-53 part A): file nodes for any language, JavaScript by name,
links from code to the files it loads, and a branch that only changes such files."""
import subprocess
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

from codegraph import __main__ as cli, branches, export, files, indexers, javascript, loads, python, setup
from codegraph.graph import Graph

HTML = '''<!doctype html>
<html><head><style>.a { color: red; }</style></head>
<body>
<script>
const esc = s => String(s).replace(/[&<>"]/g, c => ({ "&": "&amp;" }[c]));
function draw() {
  const ring = (i) => { line(i); };
  ring(1);
  label(`{ not a brace ${esc("x")}`);
}
function line(i) { return i; }
async function load() { await fetch("/api/repos"); draw(); }
class Box {
  constructor(x) { this.x = x; }
  put(item) { draw(); return item; }
}
</script>
</body></html>
'''

JS = '''// helpers
export function label(text) {
  return "<b>" + text + "</b>";  // { in a string
}
export const twice = (n) => n * 2;
const theme = "theme.css";
'''

PAGE_PY = '''
from pathlib import Path

HERE = Path(__file__).parent


def write_page(out):
    page = (HERE / "viewer.html").read_text()
    return page


def other():
    return "guide.md"  # two files are named guide.md: no link
'''


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout


def make_repo(tmp: str, extra=None) -> Path:
    repo = Path(tmp)
    tree = {
        "app/__init__.py": "",
        "app/page.py": PAGE_PY,
        "app/viewer.html": HTML,
        "app/ui.js": JS,
        "app/theme.css": "body { color: black; }\n",
        "README.md": "# demo\n",
        "docs/guide.md": "# docs\n",
        "app/guide.md": "# app\n",
        "tests/fixtures/setup.cfg": "[a]\n",
        "app/conf.py": 'CFG = "setup.cfg"\n',
        "logo.png": None,  # binary
        ".codegraph/meta.json": "{}",
        **(extra or {}),
    }
    for rel, text in tree.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if text is None:
            p.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00binary")
        else:
            p.write_text(textwrap.dedent(text) if rel.endswith(".py") else text, encoding="utf-8")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", ".")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    return repo


def build(repo: Path) -> Graph:
    g = Graph("demo", "main", "x")
    python.build(g, repo, log=lambda *a: None)
    javascript.build(g, repo, log=lambda *a: None)
    files.build(g, repo, log=lambda *a: None)
    loads.link(g, repo, log=lambda *a: None)
    return g


class Fallback(unittest.TestCase):
    def test_every_tracked_text_file_is_a_file_node(self):
        with tempfile.TemporaryDirectory() as tmp:
            g = build(make_repo(tmp))
        css = g.nodes["file:app/theme.css"]
        self.assertEqual((css.kind, css.lang, css.group), ("file", "files", "app"))
        self.assertEqual(g.nodes["file:README.md"].group, "(root)")
        self.assertNotIn("file:logo.png", g.nodes)            # binary
        self.assertNotIn("file:.codegraph/meta.json", g.nodes)  # the status file itself
        self.assertEqual(g.nodes["file:app/page.py"].lang, "python")  # an adapter's file stays its own


class JavaScript(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.g = build(make_repo(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def node(self, file, name):
        return self.g.nodes[f"js:{file}:{name}"]

    def test_functions_in_a_script_block_with_their_lines(self):
        draw = self.node("app/viewer.html", "draw")
        self.assertEqual((draw.name, draw.kind, draw.lang, draw.line, draw.end), ("draw()", "function", "javascript", 6, 10))
        self.assertEqual(self.node("app/viewer.html", "draw.ring").name, "draw.ring()")
        self.assertEqual(self.node("app/viewer.html", "esc").line, 5)   # a regex with a quote did not break the scan
        self.assertEqual(self.node("app/viewer.html", "line").line, 11)  # a brace in a template did not either
        self.assertEqual(self.node("app/viewer.html", "Box").kind, "class")
        self.assertEqual(self.node("app/viewer.html", "Box.put").name, "Box.put()")
        self.assertIn(("file:app/viewer.html", "js:app/viewer.html:draw", "contains", "exact"), self.g.edges)
        self.assertIn(("js:app/viewer.html:draw", "js:app/viewer.html:draw.ring", "contains", "exact"), self.g.edges)

    def test_calls_by_name_across_files(self):
        e = self.g.edges
        self.assertIn(("js:app/viewer.html:draw.ring", "js:app/viewer.html:line", "calls", "name"), e)
        self.assertIn(("js:app/viewer.html:load", "js:app/viewer.html:draw", "calls", "name"), e)
        self.assertIn(("js:app/viewer.html:Box.put", "js:app/viewer.html:draw", "calls", "name"), e)
        self.assertIn(("js:app/viewer.html:draw", "js:app/ui.js:label", "calls", "name"), e)
        self.assertEqual(self.node("app/ui.js", "twice").line, 5)
        self.assertNotIn("js:app/ui.js:if", self.g.nodes)


class Scanner(unittest.TestCase):
    def names(self, text):
        code, strings = javascript.scan(text)
        return sorted(d[0] for d in javascript.declarations(code)), code, strings

    def test_templates_in_templates(self):
        text = "function a() { return `<p>${x ? `<b>${esc(y)}</b> {` : \"}\"}</p>`; }\nfunction b() {}\n"
        names, code, strings = self.names(text)
        self.assertEqual(names, ["a", "b"])
        self.assertIn("esc(", code)             # code inside ${...} counts
        self.assertNotIn("<p>", code)           # template text does not
        self.assertEqual(code.count("\n"), 2)

    def test_two_arrows_in_one_const_and_a_division(self):
        names, _, _ = self.names("const sx = i => i / 2, sy = i => i / 3;\nfunction c() { return /[\"{]/; }\nfunction d() {}\n")
        self.assertEqual(names, ["c", "d", "sx", "sy"])


    def spans(self, text):
        code, _ = javascript.scan(text)
        return {d[0]: code.count("\n", 0, d[3]) + 1 for d in javascript.declarations(code)}

    def test_braces_in_the_parameters_are_not_the_body(self):
        self.assertEqual(self.spans("function Card({ title }) {\n  go();\n}\n"), {"Card": 3})
        self.assertEqual(self.spans("function f(opts = {}) {\n  go();\n}\n"), {"f": 3})
        self.assertEqual(self.spans("const g = ({ a }, b = h()) => {\n  go();\n};\n"), {"g": 3})
        self.assertEqual(self.spans("const k = function ({ a }) {\n  go();\n};\n"), {"k": 3})
        self.assertEqual(self.spans("class A {\n  put({ x }) {\n    go();\n  }\n}\n"), {"A": 5, "put": 4})

    def test_typescript_return_types_and_overloads(self):
        self.assertEqual(self.spans("function t(a: string): { b: number } {\n  go();\n}\n"), {"t": 3})
        self.assertEqual(self.spans("function p<T>(a: T): Promise<T> {\n  go();\n}\n"), {"p": 3})
        for end in (";", ""):
            code, _ = javascript.scan(f"function ov(a: string): void{end}\nfunction ov(a: any) {{\n  go();\n}}\n")
            self.assertEqual([d[0] for d in javascript.declarations(code)], ["ov"])

    def test_a_long_line_stays_fast(self):
        text = "x = {" + ", ".join(f"key{i}: value{i}" for i in range(40000)) + "};\n"
        start = time.perf_counter()
        javascript.declarations(javascript.scan(text)[0])
        self.assertLess(time.perf_counter() - start, 10)  # it was minutes

    def test_a_bundle_is_a_file_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            g = build(make_repo(tmp, {"dist/bundle.js": "function a(){return 1}" * 3000}))
        self.assertEqual(g.nodes["file:dist/bundle.js"].lang, "files")
        self.assertNotIn("js:dist/bundle.js:a", g.nodes)


class Loads(unittest.TestCase):
    def test_a_very_long_python_expression(self):
        with tempfile.TemporaryDirectory() as tmp:
            g = build(make_repo(tmp, {"app/gen.py": "X = " + " + ".join(['"a"'] * 1500) + "\n"}))
        self.assertIn("file:app/gen.py", g.nodes)

    def test_a_string_naming_one_file_links_to_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            g = build(make_repo(tmp))
        self.assertIn(("py:app/page.py:write_page", "file:app/viewer.html", "uses", "name"), g.edges)
        self.assertIn(("file:app/ui.js", "file:app/theme.css", "uses", "name"), g.edges)  # a module-level string
        self.assertFalse([e for e in g.edges if e[1].endswith("guide.md")])  # two guide.md: ambiguous
        self.assertFalse([e for e in g.edges if e[1].endswith("setup.cfg")])  # sample data


class Branch(unittest.TestCase):
    def test_a_branch_that_only_changes_non_python_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp)
            g = build(repo)
            git(repo, "checkout", "-q", "-b", "style")
            (repo / "app/theme.css").write_text("body { color: blue; }\n", encoding="utf-8")
            html = (repo / "app/viewer.html").read_text(encoding="utf-8")
            (repo / "app/viewer.html").write_text(html.replace("<style>", "<style>\n/* new */"), encoding="utf-8")
            git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "style")
            b = next(x for x in branches.overlay(g, str(repo), "main") if x["name"] == "style")
        self.assertIn("file:app/theme.css", b["changed"])
        self.assertIn("file:app/viewer.html", b["changed"])
        self.assertEqual(b["impact"].get("py:app/page.py:write_page"), 1)  # loads viewer.html
        self.assertEqual(b["impact"].get("file:app/ui.js"), 1)              # names theme.css
        self.assertNotIn("py:app/page.py:other", b["impact"])
        self.assertEqual(b["shown"], ["file:app/theme.css", "file:app/viewer.html"])  # what the cards count


    def test_odd_names_and_new_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp, {"app/thème.css": "a {}\n", "app/two words.css": "a {}\n",
                                   "app/q.sql": "++ x\n-- note\nselect 1;\n"})
            g = build(repo)
            git(repo, "checkout", "-q", "-b", "odd")
            for f in ("app/thème.css", "app/two words.css"):
                (repo / f).write_text("b {}\n", encoding="utf-8")
            (repo / "app/q.sql").write_text("++ y\nselect 2;\n", encoding="utf-8")
            (repo / "app/new.css").write_text("c {}\n", encoding="utf-8")
            git(repo, "add", ".")
            git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "odd")
            b = next(x for x in branches.overlay(g, str(repo), "main") if x["name"] == "odd")
        self.assertEqual(b["shown"], ["file:app/q.sql", "file:app/thème.css", "file:app/two words.css"])
        self.assertEqual(len(b["files"]), 4)
        self.assertEqual(b["new"], 1)


class MissingTool(unittest.TestCase):
    def test_a_file_from_the_status_file_keeps_its_language(self):
        shipped, g = Graph(), Graph()
        shipped.file_node("src/lib.rs", "rust", "demo")
        g.file_node("src/lib.rs", files.LANG, "src")  # no rust-analyzer: the files adapter took it
        cli.use_shipped(g, shipped, "rust", [])
        self.assertEqual((g.nodes["file:src/lib.rs"].lang, g.nodes["file:src/lib.rs"].group), ("rust", "demo"))


class Export(unittest.TestCase):
    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp)
            g = build(repo)
            export.write(g, repo)
            back = export.read(repo)[0]
        self.assertEqual(set(g.nodes), set(back.nodes))
        self.assertEqual({e for e in g.edges}, {e for e in back.edges})


class OlderStatusFile(unittest.TestCase):
    def test_a_status_file_from_before_is_out_of_date(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp)
            export.write(build(repo), repo)
            meta = export.read(repo)[1]
            meta["commit"] = git(repo, "rev-parse", "HEAD").strip()
            self.assertEqual(setup.freshness(repo, meta, meta["commit"])[0], "current")
            meta.pop("reads")  # written by codegraph 0.2.0
            self.assertEqual(setup.freshness(repo, meta, meta["commit"])[0], "stale")


class Coverage(unittest.TestCase):
    def setUp(self):  # as on a machine without the indexers
        self.find = mock.patch.object(indexers, "find", lambda tool: None)
        self.find.start()
        self.addCleanup(self.find.stop)

    def test_what_covers_each_language(self):
        with tempfile.TemporaryDirectory() as tmp:
            lines = files.coverage(make_repo(tmp))
        self.assertIn("python (ast)", lines)
        self.assertIn("javascript (by name, 2 files)", lines)
        self.assertIn("files (file only, 5 files)", lines)  # theme.css, README.md, two guide.md; not the png

    def test_setup_and_doctor_say_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_repo(tmp)
            state = setup.inspect(repo, None)
            block = "\n".join(setup.doctor_block({"name": "demo", "path": str(repo)}))
        self.assertIn("javascript (by name, 2 files)", state["coverage"])
        self.assertIn("languages javascript (by name, 2 files), python (ast), files (file only, 5 files)", block)


if __name__ == "__main__":
    unittest.main()
