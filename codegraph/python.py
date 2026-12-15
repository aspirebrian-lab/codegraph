"""Python adapter (.py files), with Python's own `ast` module: nothing to install.

Nodes are files (modules), classes, functions and methods (`Class.method()`).
Uses are resolved through what Python itself makes clear, and marked `exact`:
the imports of a file, names defined in the same module, `self.x` and `cls.x`
inside a class, and variables whose class is known from an annotation
(`graph: Graph`) or a construction (`g = Graph()`). A method call on anything
else is linked only when exactly one method in the repository has that name,
and then marked `name`.
"""
from __future__ import annotations

import ast
import os
from pathlib import Path

from .graph import Graph, Node

LANG = "python"
SKIP_DIRS = {".git", ".venv", "venv", "env", "build", "dist", "node_modules", "__pycache__",
             "target", "site-packages", ".tox", ".mypy_cache", ".pytest_cache"}
# Method names that builtins and the standard library use everywhere: linking
# `x.get()` to the one `get` of the repository would mostly be wrong.
COMMON = {"get", "set", "append", "extend", "insert", "pop", "remove", "clear", "copy", "update",
          "items", "keys", "values", "add", "discard", "sort", "index", "count", "split", "join",
          "strip", "lstrip", "rstrip", "replace", "format", "startswith", "endswith", "lower",
          "upper", "encode", "decode", "read", "write", "close", "open", "run", "send", "find",
          "match", "search", "group", "groups", "exists", "mkdir", "unlink", "glob", "load", "dump",
          "loads", "dumps", "setdefault", "most_common", "is_file", "is_dir", "relative_to",
          "read_text", "write_text", "resolve", "parse", "main", "__init__"}


def files(repo: Path) -> list:
    out = []
    for root, dirs, names in os.walk(repo):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
        out += [Path(root) / n for n in sorted(names) if n.endswith(".py")]
    return out


def _module(rel: str) -> str:
    """`codegraph/query.py` -> `codegraph.query`, `pkg/__init__.py` -> `pkg`."""
    parts = rel[:-3].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _group(path: Path, repo: Path) -> str:
    """The top package a file belongs to, else its folder."""
    folder = path.parent
    top = None
    while folder != repo and (folder / "__init__.py").exists():
        top = folder
        folder = folder.parent
    chosen = top or path.parent
    return chosen.relative_to(repo).as_posix() if chosen != repo else "(root)"


def _doc(node) -> str:
    text = ast.get_docstring(node) or ""
    return text.strip().split("\n")[0][:200]


class _Module:
    """What one file defines and imports."""

    def __init__(self, rel: str, tree: ast.Module, fid: str):
        self.rel, self.tree, self.fid = rel, tree, fid
        self.name = _module(rel)
        self.defs = {}       # top-level name -> node id
        self.classes = {}    # class name -> {method name -> node id}
        self.imports = {}    # local name -> ("module", dotted) or ("from", dotted, attr)


def _absolute(module: _Module, level: int, name: str | None) -> str:
    """The dotted module of `from <level dots><name> import ...` in `module`."""
    if not level:
        return name or ""
    package = module.name.split(".")
    if not module.rel.endswith("__init__.py"):
        package = package[:-1]
    package = package[: len(package) - (level - 1)] if level > 1 else package
    return ".".join(p for p in [*package, name or ""] if p)


def build(graph: Graph, repo: Path, log=print) -> None:
    paths = files(repo)
    if not paths:
        return
    modules = {}  # dotted name -> _Module
    for p in paths:
        rel = p.relative_to(repo).as_posix()
        try:
            tree = ast.parse(p.read_text(encoding="utf-8", errors="replace"), filename=rel)
        except (SyntaxError, ValueError):
            log(f"  python: {rel} does not parse; skipped")
            continue
        group = _group(p, repo)
        fid = graph.file_node(rel, LANG, group)
        graph.nodes[fid].doc = _doc(tree)
        m = _Module(rel, tree, fid)
        modules[m.name] = m
        _define(graph, m, tree.body, fid, "", None, group)
        for stmt in ast.walk(tree):
            if isinstance(stmt, ast.Import):
                for a in stmt.names:
                    local = a.asname or a.name.split(".")[0]
                    m.imports[local] = ("module", a.name if a.asname else a.name.split(".")[0])
            elif isinstance(stmt, ast.ImportFrom):
                base = _absolute(m, stmt.level, stmt.module)
                for a in stmt.names:
                    if a.name != "*":
                        m.imports[a.asname or a.name] = ("from", base, a.name)

    methods = {}  # method name -> node ids, over the whole repository
    for m in modules.values():
        for members in m.classes.values():
            for name, nid in members.items():
                methods.setdefault(name, []).append(nid)

    resolver = _Resolver(graph, modules, methods)
    edges = len(graph.edges)
    for m in modules.values():
        resolver.module(m)
    log(f"  python: {len(modules)} files, {len(graph.edges) - edges} links")


def _define(graph: Graph, m: _Module, body, parent: str, prefix: str, owner, group: str) -> None:
    """Adds the classes and functions in `body` as nodes, nested ones with a dotted name."""
    for stmt in body:
        if isinstance(stmt, ast.ClassDef):
            name = prefix + stmt.name
            nid = f"py:{m.rel}:{name}"
            graph.add(Node(nid, name, "class", LANG, m.rel, stmt.lineno,
                           getattr(stmt, "end_lineno", stmt.lineno), _doc(stmt), group))
            graph.link(parent, nid, "contains")
            if not prefix:
                m.defs[stmt.name] = nid
                m.classes[stmt.name] = {}
            _define(graph, m, stmt.body, nid, name + ".", stmt.name if not prefix else None, group)
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            name = prefix + stmt.name
            nid = f"py:{m.rel}:{name}"
            graph.add(Node(nid, name + "()", "function", LANG, m.rel, stmt.lineno,
                           getattr(stmt, "end_lineno", stmt.lineno), _doc(stmt), group))
            graph.link(parent, nid, "contains")
            if not prefix:
                m.defs[stmt.name] = nid
            elif owner:
                m.classes[owner][stmt.name] = nid
            _define(graph, m, stmt.body, nid, name + ".", None, group)
        elif isinstance(stmt, (ast.If, ast.Try, ast.With, ast.AsyncWith)):
            # Definitions under `if TYPE_CHECKING:`, `try:` and the like still count.
            for part in ("body", "orelse", "finalbody"):
                _define(graph, m, getattr(stmt, part, []) or [], parent, prefix, owner, group)
            for handler in getattr(stmt, "handlers", []):
                _define(graph, m, handler.body, parent, prefix, owner, group)


class _Resolver:
    def __init__(self, graph: Graph, modules: dict, methods: dict):
        self.g, self.modules, self.methods = graph, modules, methods

    # ---- what a name means ----
    def _target_module(self, dotted: str):
        return self.modules.get(dotted)

    def _from(self, base: str, attr: str):
        """`from base import attr`: a definition in `base`, or the module `base.attr`."""
        mod = self._target_module(base)
        if mod and attr in mod.defs:
            return ("def", mod.defs[attr], mod, attr)
        if mod and attr in mod.imports:  # re-exported
            return self._name(mod, attr, depth=1)
        sub = self._target_module(f"{base}.{attr}" if base else attr)
        if sub:
            return ("module", sub.fid, sub, None)
        return None

    def _name(self, m: _Module, name: str, depth: int = 0):
        if name in m.defs:
            return ("def", m.defs[name], m, name)
        imp = m.imports.get(name)
        if not imp or depth > 3:
            return None
        if imp[0] == "module":
            mod = self._target_module(imp[1])
            return ("module", mod.fid, mod, None) if mod else None
        return self._from(imp[1], imp[2])

    def _class_of(self, m: _Module, annotation):
        """The class (module, class name) an annotation or a constructor call names."""
        if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
            try:
                annotation = ast.parse(annotation.value, mode="eval").body
            except SyntaxError:
                return None
        hit = self._expr(m, annotation, None, {})
        if hit and hit[0] == "def" and hit[3] in hit[2].classes:
            return (hit[2], hit[3])
        return None

    def _member(self, mod: _Module, cls: str, attr: str):
        nid = mod.classes.get(cls, {}).get(attr)
        return ("def", nid, mod, None) if nid else None

    def _expr(self, m: _Module, node, cls, typed):
        """What `node` (a Name or an Attribute chain) points to, or None."""
        if isinstance(node, ast.Name):
            if node.id in typed:
                return None
            return self._name(m, node.id)
        if isinstance(node, ast.Attribute):
            inner = node.value
            if isinstance(inner, ast.Name) and inner.id in ("self", "cls") and cls:
                return self._member(m, cls, node.attr)
            if isinstance(inner, ast.Name) and inner.id in typed:
                mod, klass = typed[inner.id]
                return self._member(mod, klass, node.attr)
            base = self._expr(m, inner, cls, typed)
            if base and base[0] == "module":
                mod = base[2]
                return self._name(mod, node.attr) or self._from(mod.name, node.attr)
            if base and base[0] == "def" and base[3] in base[2].classes:
                return self._member(base[2], base[3], node.attr)
        return None

    # ---- walking the code ----
    def module(self, m: _Module) -> None:
        self._body(m, m.tree.body, m.fid, None, "")

    def _body(self, m: _Module, body, src: str, cls, prefix: str, typed=None) -> None:
        typed = dict(typed or {})
        for stmt in body:
            if isinstance(stmt, ast.ClassDef):
                nid = f"py:{m.rel}:{prefix}{stmt.name}"
                for expr in [*stmt.bases, *stmt.decorator_list]:
                    self._uses(m, expr, nid, None, typed)
                self._body(m, stmt.body, nid, stmt.name if not prefix else None, f"{prefix}{stmt.name}.")
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                nid = f"py:{m.rel}:{prefix}{stmt.name}"
                local = {}
                args = stmt.args
                for a in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]:
                    if a is None:
                        continue
                    if a.annotation is not None:
                        self._uses(m, a.annotation, nid, cls, typed)
                        known = self._class_of(m, a.annotation)
                        if known:
                            local[a.arg] = known
                for expr in [*stmt.decorator_list, *args.defaults, *args.kw_defaults]:
                    if expr is not None:
                        self._uses(m, expr, nid, cls, typed)
                if stmt.returns is not None:
                    self._uses(m, stmt.returns, nid, cls, typed)
                self._body(m, stmt.body, nid, cls, f"{prefix}{stmt.name}.", {**typed, **local})
            else:
                self._statement(m, stmt, src, cls, typed)

    def _statement(self, m: _Module, stmt, src: str, cls, typed: dict) -> None:
        # A variable that gets a known class keeps it for the rest of the body.
        if isinstance(stmt, ast.Assign) and isinstance(stmt.value, ast.Call):
            known = self._class_of(m, stmt.value.func)
            for target in stmt.targets:
                if isinstance(target, ast.Name) and known:
                    typed[target.id] = known
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            known = self._class_of(m, stmt.annotation)
            if known:
                typed[stmt.target.id] = known
        nested = [s for s in ast.iter_child_nodes(stmt)
                  if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
        if nested:  # a def inside an if/with/try: walk it as a body
            prefix = src.split(":", 2)[2] + "." if src.startswith("py:") else ""
            self._body(m, nested, src, cls, prefix, typed)
        self._uses(m, stmt, src, cls, typed, skip=nested)

    def _uses(self, m: _Module, root, src: str, cls, typed: dict, skip=()) -> None:
        calls = {id(n.func) for n in ast.walk(root) if isinstance(n, ast.Call)}
        inner = set()
        for n in ast.walk(root):
            if n in skip:
                inner.update(id(x) for x in ast.walk(n))
        seen_attr_values = set()
        for n in ast.walk(root):
            if id(n) in inner or id(n) in seen_attr_values:
                continue
            if isinstance(n, (ast.Import, ast.ImportFrom)):
                continue
            if not isinstance(n, (ast.Name, ast.Attribute)):
                continue
            if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load):
                continue
            kind = "calls" if id(n) in calls else "uses"
            hit = self._expr(m, n, cls, typed)
            if hit:
                if isinstance(n, ast.Attribute):
                    # `a.b.c`: the inner parts are not separate uses.
                    seen_attr_values.update(id(x) for x in ast.walk(n.value))
                self.g.link(src, hit[1], kind, "exact")
            elif isinstance(n, ast.Attribute) and kind == "calls" and n.attr not in COMMON:
                found = self.methods.get(n.attr, [])
                if len(found) == 1:
                    self.g.link(src, found[0], "calls", "name")
