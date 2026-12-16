"""Which tests reach a symbol, or what a branch changes, and the command that runs only those.

The graph holds tests like any other code. A test is known by its name (Python), its attribute in
the source (Rust, C#), its kind (Marteko) or its file (JavaScript, where a test is a call and no
symbol). "Reached" means that the links lead from the test to the symbol, not that a line ran.

Some links are made by the test runner or by the language, not by a name in the code. They are
added here: `setUp` and pytest fixtures, a class and its `__init__`, a function and the functions
inside it.
"""
from __future__ import annotations

import ast
import re
import shlex
import tempfile
from collections import defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath

from . import added, branches as br, indexers, javascript, python
from .graph import Graph, Node
from .rank import TEST as TEST_FILE

PY_TEST_FILE = re.compile(r"(^|/)(test[^/]*|[^/]*_test)\.py$")  # what unittest and pytest look in
PY_TEST_ONLY = re.compile(r"(^|/)(tests?([_A-Z0-9][^/]*)?|[^/]*_test)\.py$")  # `testing.py` is no test
JS_TEST_FILE = re.compile(r"[._-](test|spec)\.[^/]*$|(^|/)(__tests__|tests?|specs?)/")
JS_TEST = re.compile(r"(?<![\w$.])(test|it|describe|suite)\b[\w.]*\s*\(")
ATTRIBUTE = {"rust": re.compile(r"#\[\s*(?:\w+::)*(test|rstest|test_case)\b"),
             "csharp": re.compile(r"[\[,]\s*(?:[A-Z]\w*\.)*(Fact|Theory|TestMethod|DataTestMethod|TestCaseSource|TestCase|Test)"
                                  r"(?:Attribute)?\s*[\](,]")}
# These make several tests with names of their own, so a filter on the method's name misses them.
MANY = {"rstest", "test_case", "TestCase", "TestCaseSource"}
AROUND = {"setUp", "tearDown", "asyncSetUp", "asyncTearDown", "setUpClass", "tearDownClass",
          "setup_method", "teardown_method", "setup_class", "teardown_class"}
AROUND_MODULE = {"setUpModule", "tearDownModule", "setup_module", "teardown_module",
                 "setup_function", "teardown_function"}
PLAIN_BASES = {"object", "ABC", "Generic", "Protocol"}  # they say nothing about who runs a class
PYTEST = (("pytest.ini", ""), (".pytest.ini", ""), ("pyproject.toml", "[tool.pytest"), ("setup.cfg", "[tool:pytest]"),
          ("tox.ini", "[pytest]"))
MOD = re.compile(r"\bmod\s+(\w+)\s*\{")
NAMESPACE = re.compile(r"\bnamespace\s+([\w.]+)\s*([{;])")
DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)


def bare(name: str) -> str:
    """`Cart.r#match()` -> `match`."""
    return added.short(name).replace("r#", "")


def words(text: str) -> set:
    return set(re.findall(r"[\w$]+", text))


def own(lines: list, d, decls: list, lang: str) -> list:
    """The lines of a declaration with what decorates it, without the declarations inside it.
    Only in Python does the space before a line mean something."""
    def first(x):
        at = x.line - 1
        while at > 0 and lines[at - 1].strip().startswith(("@", "#[", "[")):
            at -= 1
        return at
    inner = set()
    for o in decls:
        if o is not d and d.line <= o.line and o.end <= d.end and (o.line, o.end) != (d.line, d.end):
            inner.update(range(first(o), o.end))
    kept = [lines[i].rstrip() for i in range(first(d), min(d.end, len(lines))) if i not in inner and lines[i].strip()]
    if lang != "python" or not kept:
        return [line.strip() for line in kept]
    indent = len(kept[0]) - len(kept[0].lstrip())
    return [line[:indent].strip() + line[indent:] for line in kept]


def statements(body: list):
    """The statements of a body, also those under an `if`, `try` or `with` (not `if __name__ == ..`)."""
    for s in body:
        yield s
        if isinstance(s, (ast.If, ast.Try, ast.With, ast.AsyncWith)) and not (
                isinstance(s, ast.If) and any(getattr(n, "id", "") == "__name__" for n in ast.walk(s.test))):
            for part in ("body", "orelse", "finalbody"):
                yield from statements(getattr(s, part, None) or [])
            for handler in getattr(s, "handlers", ()):
                yield from statements(handler.body)


def last(node) -> str:
    """The last name of `a.b.c`, `a.b.c(..)` or `c[..]`."""
    while isinstance(node, (ast.Call, ast.Subscript)):
        node = node.func if isinstance(node, ast.Call) else node.value
    return node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", "")


def marked(nodes: list) -> set:
    """The fixtures that `usefixtures("a", "b")` names in these expressions."""
    return {a.value for n in nodes for c in ast.walk(n) if isinstance(c, ast.Call) and last(c) == "usefixtures"
            for a in c.args if isinstance(a, ast.Constant) and isinstance(a.value, str)}


@dataclass
class PyClass:
    """A Python class that can hold tests, or that such a class comes from."""
    id: str
    name: str
    methods: dict = field(default_factory=dict)  # name -> node id
    bases: list = field(default_factory=list)    # node ids of the classes it comes from, as written
    loose: set = field(default_factory=set)      # names of bases that are not in the graph
    asks: set = field(default_factory=set)       # fixtures for all its tests
    own: list = field(default_factory=list)      # (node id, names after `self.`)


class Tests:
    """The tests of a graph, or of the graph with one branch laid over it."""

    def __init__(self, graph, repo: str, base_dir: Path, branch: dict = None):
        self.repo, self.base_dir, self.branch = repo, Path(base_dir), branch
        self.nodes, self.edges = dict(graph.nodes), set(graph.edges)
        self.known = graph.nodes
        self.seen, self.trees, self.pytest = {}, {}, None
        self.texts = {}  # path -> text or None
        # Of the branch: the symbols that are new, changed or deleted, and the files compared for that.
        self.new, self.changed, self.gone, self.compared = set(), set(), set(), set()
        if branch:
            self._lay_over(graph, branch)
        self.inside = defaultdict(list)  # file -> its symbols
        for n in self.nodes.values():
            if n.kind != "file":
                self.inside[n.file].append(n)
        self.tests = {i for i, n in self.nodes.items() if self._is_test(n)}
        self.unsure = set()  # Python tests of which it is not clear what runs them
        self._hidden_links()
        self._python_tests()

    # ---- the branch ----
    def _lay_over(self, graph, b: dict) -> None:
        """Symbols get the place they have on the branch; what it deletes goes, what it adds comes.
        Both sides of a file are compared by name, so lines that moved do not count as a change."""
        pairs = added._changed_files(self.repo, graph.base, b["ref"])
        fork = br.git(self.repo, "merge-base", graph.base, b["ref"]).strip()
        texts = iter(added._contents(self.repo, [x for old, new in pairs for x in (f"{fork}:{old or new}", f"{b['ref']}:{new}")]))
        by_file, bodies = defaultdict(list), {}  # bodies: id -> the words in it before and now
        for n in graph.nodes.values():
            by_file[n.file].append(n)
        for path, (_, _, status) in br.changed_lines(self.repo, graph.base, b["ref"]).items():
            if status == "deleted":
                self.compared.add(path)
                self.gone |= {n.id for n in by_file.pop(path, ())}
        for old, path in pairs:
            before, now = next(texts), next(texts)
            self.texts[path] = now
            source = added.read(path, now) if now is not None else None
            was = added.read(old, before) if old and before is not None else None
            if source and (was or not old):
                self.compared.add(old or path)
                self._compare(by_file.get(old or path, ()), path, was, source, before or "", now, bodies)
            else:
                self.nodes.update({n.id: replace(n, file=path) for n in by_file.get(old or path, ())})
        for i in self.gone:
            self.nodes.pop(i, None)
        found = added.by_branch(added.Names(graph), self.repo, graph.base, b, every=True)
        self.new = {n["id"] for n in found["nodes"]}
        self.nodes.update({n["id"]: Node(**n) for n in found["nodes"]})

        def name(i):
            return bare((self.nodes.get(i) or self.known[i]).name)

        def left(s, d):  # the call that this link stands for is not there any more
            before, now = bodies.get(s, ((), ()))
            return s in self.gone or (self.known[d].kind not in ("file", "module") and name(d) in before and name(d) not in now)
        self.edges = {e for e in self.edges if e[2] == "contains" or not left(e[0], e[1])}
        python_too = self._python_links(b["ref"], {new for _, new in pairs if new.endswith(".py")})
        for s, d, kind, how in found["edges"]:
            if kind != "contains" and python_too and self.nodes[s].lang == "python":
                continue
            if s in self.new or d in self.new or (s in bodies and name(d) not in bodies[s][0]):
                self.edges.add((s, d, kind, how))

    def _python_links(self, ref: str, changed: set) -> bool:
        """The links to and from the changed Python files as the adapter finds them in the code of
        the branch: it knows imports and the class of a variable, which a name alone does not say."""
        if not changed:
            return False
        listed = br.git(self.repo, "ls-tree", "-r", "-z", ref).split("\0")
        paths = [p for meta, _, p in (x.partition("\t") for x in listed)
                 if p.endswith(".py") and meta.startswith("100") and "\n" not in p]
        graph = Graph()
        with tempfile.TemporaryDirectory() as tmp:
            for path, text in zip(paths, added._contents(self.repo, [f"{ref}:{p}" for p in paths])):
                try:
                    (Path(tmp) / path).parent.mkdir(parents=True, exist_ok=True)
                    (Path(tmp) / path).write_text(text or "", encoding="utf-8")
                except OSError:  # a name that this system cannot have
                    continue
            python.build(graph, Path(tmp), log=lambda *_: None)
        place = {(n.file, n.name): n.id for n in self.nodes.values() if n.lang == "python"}
        ids = {n.id: place.get((n.file, n.name)) for n in graph.nodes.values()}
        for s, d, kind, how in graph.edges:
            if kind != "contains" and ids[s] and ids[d] and changed & {graph.nodes[s].file, graph.nodes[d].file}:
                self.edges.add((ids[s], ids[d], kind, how))
        return True

    def _compare(self, nodes, path: str, was, source, before: str, now: str, bodies: dict) -> None:
        """Finds for the symbols of one file where they are on the branch, and if they changed."""
        fresh = {id(d) for d in added.new_in(was, source)}
        sides = []
        for side, text in ((was, before), (source, now)):
            places, lines = defaultdict(list), text.replace("\r\n", "\n").split("\n")
            for d in side.decls if side else ():
                if id(d) not in fresh:
                    places[added.plain(d.name).replace("r#", "")].append(d)
            sides.append((places, lines, side.code.split("\n") if side else []))
        (olds, old_lines, old_code), (news, new_lines, new_code) = sides
        for n in sorted(nodes, key=lambda n: n.line):
            self.nodes[n.id] = replace(n, file=path)
            if n.kind == "file":
                bodies[n.id] = (words("\n".join(old_code)), words("\n".join(new_code)))
                continue
            key = added.plain(n.name).replace("r#", "")
            a, d = (olds[key].pop(0) if olds[key] else None), (news[key].pop(0) if news[key] else None)
            if d:
                self.nodes[n.id] = replace(n, file=path, line=d.line, end=d.end)
            if a and d:
                bodies[n.id] = (words("\n".join(old_code[a.line - 1:a.end])), words("\n".join(new_code[d.line - 1:d.end])))
                if own(old_lines, a, was.decls, source.lang) != own(new_lines, d, source.decls, source.lang):
                    self.changed.add(n.id)
            elif a:
                self.gone.add(n.id)

    def text(self, path: str):
        """A file as it is in the graph's commit, or on the branch."""
        if path not in self.texts:
            at = self.base_dir / path
            if at.is_file():
                self.texts[path] = at.read_text(encoding="utf-8", errors="replace")
            else:
                self.texts[path] = added._contents(self.repo, [f"{self.branch['ref']}:{path}"])[0] if self.branch else None
        return self.texts[path]

    # ---- what is a test ----
    def _is_test(self, n) -> bool:
        if n.lang == "python":
            return False  # _python_tests
        if n.lang in ATTRIBUTE:
            return n.kind == "function" and bool(self._attribute(n))
        if n.lang in ("javascript", "typescript"):
            return n.kind == "file" and bool(JS_TEST_FILE.search(n.file)) and bool(JS_TEST.search(self.text(n.file) or ""))
        return n.kind == "test"

    def _attribute(self, n) -> str:
        """The attribute that makes a Rust or C# function a test, or ""."""
        text = self.text(n.file)
        if not text or not n.line:
            return ""
        lines, first = text.split("\n"), n.line - 1
        while first > 0 and lines[first - 1].strip().startswith(("#[", "[", "//")):
            first -= 1
        head, name = [], re.compile(rf"\b{re.escape(bare(n.name))}\s*[<(]")
        for line in lines[first:n.end]:
            declared = name.search(line)
            head.append(line[:declared.start()] if declared else line)
            if declared:
                break
        found = [m.group(1) for line in head if not line.strip().startswith("//")
                 for m in ATTRIBUTE[n.lang].finditer(line)]
        return next((f for f in found if f in MANY), found[0] if found else "")

    def is_test_code(self, n) -> bool:
        """A test or what stands around it: no code that a test should reach."""
        return n.id in self.tests or bool(TEST_FILE.search(n.file)) or bool(PY_TEST_ONLY.search(n.file)) or (
            n.lang == "python" and any(m.id in self.tests for m in self.inside[n.file])) or (
            n.lang == "rust" and bool({"test", "tests"} & set(self._around(MOD, n))))

    # ---- links that no name in the code shows ----
    def _link(self, src: str, dst: str, how: str = "exact") -> None:
        if src != dst:
            self.edges.add((src, dst, "calls", how))

    def _hidden_links(self) -> None:
        """What a function holds, what making an object runs, and what module-level code made."""
        loose = defaultdict(set)  # file -> what its module-level code uses
        for s, d, kind, _ in list(self.edges):
            a, b = self.nodes.get(s), self.nodes.get(d)
            if not a or not b:
                continue
            if kind != "contains":
                if a.kind == "file" and a.lang == "python" and b.kind != "file":
                    loose[a.file].add(d)
            elif b.kind == "function" and (a.kind == "function" or (
                    a.kind == "class" and re.fullmatch(r"__\w+__", added.short(b.name)))):
                self._link(s, d)
        functions = [n for n in self.nodes.values() if n.lang == "python" and n.kind == "function"] if loose else []
        for path, used in loose.items():
            stem = PurePosixPath(path).stem if not path.endswith("__init__.py") else PurePosixPath(path).parent.name
            for s in statements(self._tree(path).body):
                value = getattr(s, "value", None)
                if not isinstance(s, (ast.Assign, ast.AnnAssign)) or value is None:
                    continue
                made = {n.id for t in getattr(s, "targets", None) or [s.target] for n in ast.walk(t) if isinstance(n, ast.Name)}
                inside = {getattr(n, "id", getattr(n, "attr", "")) for n in ast.walk(value)}
                hit = [d for d in used if added.short(self.nodes[d].name) in inside]
                if not hit:
                    continue
                for f in functions:
                    here = f.file == path
                    if (here or stem in self._words(f.file)) and made & self._words(f.file) and made & self._words(f.file, f):
                        for d in hit:
                            self._link(f.id, d, "exact" if here else "name")

    def _words(self, path: str, n=None) -> set:
        key = (path, n.id if n else "")
        if key not in self.seen:
            text = self.text(path) or ""
            self.seen[key] = words("\n".join(text.split("\n")[n.line - 1:n.end]) if n else text)
        return self.seen[key]

    def _tree(self, path: str):
        if path not in self.trees:
            try:
                self.trees[path] = ast.parse(self.text(path) or "")
            except (SyntaxError, ValueError, RecursionError):
                self.trees[path] = ast.Module(body=[], type_ignores=[])
        return self.trees[path]

    # ---- Python: which methods are tests, and what runs around them ----
    def _python_tests(self) -> None:
        uses = defaultdict(set)
        for s, d, kind, _ in self.edges:
            if kind != "contains":
                uses[s].add(d)
        self.classes, self.fixtures = {}, defaultdict(list)
        asks, wide = [], defaultdict(lambda: ([], set()))  # wide: file -> (runs for every test, fixtures)
        todo = [p for p in sorted(self.inside) if PY_TEST_FILE.search(p) or p.endswith("conftest.py")]
        for path in todo:  # grows with the files that hold a base class
            self._python_file(path, uses, asks, wide)
            for c in [c for c in self.classes.values() if self.nodes[c.id].file == path]:
                todo += [f for f in (self.nodes[b].file for b in c.bases) if f not in todo]
        for c in list(self.classes.values()):
            for nid, names in c.own:  # `self.ready()` of a class it comes from
                for name in names - set(c.methods):
                    up = next((k for k in self._line(c.id)[1:] if name in k.methods), None)
                    if up:
                        self._link(nid, up.methods[name])
            if PY_TEST_FILE.search(self.nodes[c.id].file):
                self._class_tests(c, asks)
        for nid, path, names in asks:
            if nid in self.tests:
                for around in wide[path][0]:
                    self._link(nid, around)
                names = names | wide[path][1]
            folder = path.rpartition("/")[0] + "/"
            for where, found in self.fixtures.items():  # its own, and those of the conftest.py files above it
                if where != path and not (where.endswith("conftest.py") and ("/" + folder).startswith("/" + where[:-len("conftest.py")])):
                    continue
                for name, auto, fixture in found:
                    if name in names or (auto and nid in self.tests):
                        self._link(nid, fixture)

    def _class_tests(self, c: PyClass, asks: list) -> None:
        """The tests that run as this class, with those of the classes it comes from."""
        line = self._line(c.id)
        loose = {x for k in line for x in k.loose if x.rpartition(".")[2] not in PLAIN_BASES}
        sure = any(x.startswith("unittest.") and x.endswith("TestCase") for x in loose) or (
            self._pytest() and any(x.endswith("TestCase") for x in loose))
        if not sure and not loose and not added.short(c.name).startswith("Test"):
            return  # a mixin: it runs as part of another class
        methods = {}
        for k in line:
            for name, nid in k.methods.items():
                methods.setdefault(name, (k, nid))
        at = self.nodes[c.id]
        for name, (k, nid) in methods.items():
            if not name.startswith("test"):
                continue
            test = nid
            if k is not c:  # it runs once more as a test of this class
                test = f"run:{c.id}:{name}"
                self.nodes[test] = Node(test, f"{c.name}.{name}()", "function", "python", at.file, at.line, at.line, group=at.group)
                self.inside[at.file].append(self.nodes[test])
                self._link(test, nid)
            self.tests.add(test)
            if not sure and (loose or not self._pytest()):
                self.unsure.add(test)
            for up in line:
                self._link(test, up.id)
            for other, (_, around) in methods.items():
                if other in AROUND:
                    self._link(test, around)
            asks.append((test, at.file, {x for up in line for x in up.asks}))

    def _line(self, cls: str) -> list:
        """A class and the classes it comes from, nearest first."""
        out = [self.classes[cls]]
        for c in out:
            out += [self.classes[b] for b in c.bases if b in self.classes and self.classes[b] not in out]
        return out

    def _python_file(self, path: str, uses, asks: list, wide) -> None:
        by_name, tree = {added.plain(n.name): n.id for n in self.inside[path]}, self._tree(path)
        alias, comes = {}, {}  # local name -> its name there, and the module
        for s in ast.walk(tree):
            if isinstance(s, (ast.Import, ast.ImportFrom)):
                for a in s.names:
                    alias[a.asname or a.name] = a.name
                    comes[a.asname or a.name] = (s.module or "") if isinstance(s, ast.ImportFrom) else a.name

        def origin(b):  # `ut.TestCase` after `import unittest as ut` -> `unittest`
            while isinstance(b, (ast.Attribute, ast.Subscript, ast.Call)):
                b = b.func if isinstance(b, ast.Call) else b.value
            return comes.get(getattr(b, "id", ""), "").split(".")[0]

        def function(s, nid):
            for d in s.decorator_list:
                if last(d) == "fixture":
                    said = {k.arg: getattr(k.value, "value", None) for k in getattr(d, "keywords", ())}
                    self.fixtures[path].append((said.get("name") or s.name, bool(said.get("autouse")), nid))
            args = s.args
            asks.append((nid, path, {a.arg for a in [*args.posonlyargs, *args.args, *args.kwonlyargs]} | marked(s.decorator_list)))

        def scope(body, prefix, cls):
            for s in statements(body):
                nid = by_name.get(prefix + getattr(s, "name", ""))
                if isinstance(s, DEFS) and nid:
                    function(s, nid)
                    if cls:
                        cls.methods[s.name] = nid
                        cls.own.append((nid, {a.attr for a in ast.walk(s) if isinstance(a, ast.Attribute)
                                              and getattr(a.value, "id", "") in ("self", "cls")}))
                    elif s.name in AROUND_MODULE:
                        wide[path][0].append(nid)
                    elif s.name.startswith("test") and PY_TEST_ONLY.search(path):
                        self.tests.add(nid)
                        if not self._pytest():
                            self.unsure.add(nid)
                elif isinstance(s, ast.ClassDef) and nid:
                    c = self.classes[nid] = PyClass(nid, prefix + s.name, asks=marked(s.decorator_list))
                    for name, module in ((alias.get(last(b), last(b)), origin(b)) for b in s.bases):
                        found = [d for d in uses[nid] if d in self.nodes and self.nodes[d].kind == "class"
                                 and added.short(self.nodes[d].name) == name]
                        c.bases += found
                        if not found:
                            c.loose.add(f"{module}.{name}" if module else name)
                    if prefix and not self._pytest():
                        c.loose.add("?")  # unittest does not look inside a class
                    scope(s.body, prefix + s.name + ".", c)
                elif isinstance(s, ast.Assign) and any(getattr(t, "id", "") == "pytestmark" for t in s.targets):
                    (cls.asks if cls else wide[path][1]).update(marked([s.value]))
                elif isinstance(s, ast.Expr) and not cls and PY_TEST_FILE.search(path):  # runs before every test of the file
                    names = {last(n) for n in ast.walk(s) if isinstance(n, ast.Call)}
                    wide[path][0].extend(d for d in uses["file:" + path] if d in self.nodes and added.short(self.nodes[d].name) in names)

        scope(tree.body, "", None)

    # ---- asking ----
    def reaching(self, start: set, depth=None, branch: bool = False) -> list:
        """[(test id, steps, found by name only)], nearest first."""
        depth = len(self.nodes) if depth is None else depth
        sure = {e for e in self.edges if e[3] == "exact"}
        steps = br.impact(self.edges, start, depth, branch)
        exact = br.impact(sure, start, depth, branch)
        out = [(t, steps.get(t, 0), t in steps and t not in exact) for t in self.tests if t in steps or t in start]
        return sorted(out, key=lambda x: (x[1], self.nodes[x[0]].file, self.nodes[x[0]].line))

    def reached(self, depth=None) -> set:
        """Everything that some test leads to."""
        down = {(d, s, kind, how) for s, d, kind, how in self.edges}
        return set(br.impact(down, set(self.tests), len(self.nodes) if depth is None else depth))

    def whole(self, nid: str) -> set:
        """A symbol with what stands in it: a class with its methods, a file with its symbols."""
        out, todo = {nid}, [nid]
        inner = defaultdict(list)
        for s, d, kind, _ in self.edges:
            if kind == "contains":
                inner[s].append(d)
        while todo:
            new = [d for d in inner[todo.pop()] if d not in out and d in self.nodes]
            out.update(new)
            todo += new
        return out

    # ---- the commands ----
    def commands(self, tests: list) -> tuple:
        """(commands that run only these tests, languages without a sure command)."""
        by_lang = defaultdict(list)
        for t in tests:
            by_lang[self.nodes[t].lang].append(self.nodes[t])
        out, unsure = [], []
        for lang, nodes in by_lang.items():
            make = {"python": self._python, "rust": self._rust, "csharp": self._csharp}.get(lang)
            found = make(nodes) if make else None
            if found:
                out += found
            else:
                unsure.append(lang)
        return out, unsure

    def _python(self, nodes: list):
        if any(n.id in self.unsure for n in nodes):
            return None
        pytest, hit, names = self._pytest(), {n.id for n in nodes}, []
        for n in nodes:
            parts = n.file[:-3].split("/")
            owner, _, test = added.plain(n.name).rpartition(".")
            if not pytest and (not all(p.isidentifier() for p in parts) or any(
                    self.text(f"{f}/__init__.py") is None for f in PurePosixPath(n.file).parents if str(f) != ".")):
                return None
            levels = [".".join(parts), owner, test] if not pytest else [n.file, *owner.split("."), test]
            levels = [x for x in levels if x]
            mates = [m for m in self.inside[n.file] if m.id in self.tests]
            if all(m.id in hit for m in mates):
                levels = levels[:1]
            elif owner and all(m.id in hit for m in mates if added.plain(m.name).startswith(owner + ".")):
                levels = levels[:-1]
            name = ("::" if pytest else ".").join(levels)
            if name not in names:
                names.append(name)
        return [f"python3 -m {'pytest' if pytest else 'unittest'} " + " ".join(shlex.quote(x) for x in names)]

    def _pytest(self) -> bool:
        if self.pytest is None:
            files = {n.file for n in self.nodes.values() if n.lang == "python"}
            self.pytest = any(self.text(path) is not None and has in self.text(path) for path, has in PYTEST) or any(
                path.endswith("conftest.py") or (PY_TEST_FILE.search(path) and re.search(
                    r"^\s*(import|from) pytest\b", self.text(path) or "", re.M)) for path in files)
        return self.pytest

    def _around(self, pattern, n) -> list:
        """The `mod` or `namespace` names around a symbol, outermost first."""
        text = self.text(n.file) or ""
        code = added._blank_rust(text) if n.lang == "rust" else indexers.blank_csharp(text)
        pairs, at = javascript._pairs(code), sum(len(line) + 1 for line in code.split("\n")[:n.line - 1])
        out = []
        for m in pattern.finditer(code):
            opened = m.end() - 1
            if m.start() <= at and (code[opened] == ";" or at < pairs.get(opened, len(code))):
                out.append(m.group(1))
        return out

    def _above(self, path: str, wanted):
        """The nearest folder above a file for which `wanted(folder)` gives something, with that."""
        for folder in PurePosixPath(path).parents:
            found = wanted("" if str(folder) == "." else f"{folder}/")
            if found:
                return "" if str(folder) == "." else f"{folder}/", found
        return None, None

    def _package(self, folder: str):
        text = self.text(folder + "Cargo.toml") or ""
        m = re.search(r"^\[package\][^\[]*?^name\s*=\s*\"([^\"]+)\"", text, re.M | re.S)
        return m and m.group(1)

    def _rust_module(self, n, folder: str):
        """The module path of the file a Rust symbol is in, or None when that is not sure."""
        # `#[path = "cart_tests.rs"] mod tests;` gives a file another name: rust-analyzer knows it.
        for m in self.inside[n.file]:
            was = self.known.get(m.id)
            if was and was.file == m.file and m.id.startswith("rs:") and re.fullmatch(r"[^#\[\]]*\(\)\.", m.id):
                path, here = m.id.split(":", 2)[2].split("/")[:-1], self._around(MOD, m)
                if not here or path[-len(here):] == here:
                    return path[:len(path) - len(here)]
        name = PurePosixPath(n.file).name
        if any(f.endswith(".rs") and re.search(rf'path\s*=\s*"[^"]*{re.escape(name)}"', self.text(f) or "")
               for f in list(self.inside)):
            return None
        parts = n.file[len(folder):-len(".rs")].split("/")
        if parts[0] == "tests":  # each file is a crate of its own
            return [] if len(parts) == 2 else None
        if parts[0] != "src":
            return None
        parts = parts[1:]
        if parts[0] == "bin":
            return [] if len(parts) == 2 else None
        if parts in (["lib"], ["main"]):
            return []
        return parts[:-1] if parts[-1] == "mod" else parts

    def _rust(self, nodes: list):
        crates = defaultdict(list)
        for n in nodes:
            folder, package = self._above(n.file, self._package)
            if not package or self._attribute(n) in MANY:
                return None
            module = self._rust_module(n, folder)
            if module is None:
                return None
            lines, name = (self.text(n.file) or "").split("\n"), bare(n.name)
            if re.search(rf"\bfn\s+r#{name}\b", "\n".join(lines[n.line - 1:n.end])):
                name = "r#" + name
            name = "::".join([*module, *self._around(MOD, n), name])
            if name not in crates[folder, package]:
                crates[folder, package].append(name)
        which = (lambda folder, package: f"-p {package}") if self.text("Cargo.toml") is not None else \
            (lambda folder, package: "--manifest-path " + shlex.quote(folder + "Cargo.toml"))
        return [f"cargo test {which(*crate)} -- --exact " + " ".join(shlex.quote(x) for x in names) for crate, names in crates.items()]

    def _project(self, folder: str):
        at = self.base_dir / folder
        found = sorted(p.name for p in at.glob("*.csproj")) if at.is_dir() else []
        return found[0] if len(found) == 1 else None

    def _csharp(self, nodes: list):
        projects = defaultdict(list)
        for n in nodes:
            folder, project = self._above(n.file, self._project)
            if not project or self._attribute(n) in MANY:
                return None
            *types, test = added.plain(n.name).split(".")
            name = ".".join([*self._around(NAMESPACE, n), "+".join(types), test])
            if name not in projects[folder + project]:
                projects[folder + project].append(name)
        return [f"dotnet test {shlex.quote(project)} --filter \"" + "|".join(f"FullyQualifiedName={x}" for x in names) + '"'
                for project, names in projects.items()]
