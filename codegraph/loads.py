"""Links from code to the files of the repository it names.

A string in code like `"viewer.html"` or `"templates/mail.txt"` that names exactly one tracked
file links the function (or the file, for module-level code) to that file, as `uses`, found
by name. A branch that changes `viewer.html` then shows `write_page()` as affected.

Python strings come from its syntax tree (docstrings left out), JavaScript strings from
`graph.refs`, which `javascript.py` fills.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

from . import files as files_mod, python
from .graph import Graph

FILE_LIKE = re.compile(r"^[\w./-]*[\w-]\.[A-Za-z][A-Za-z0-9]{0,9}$")


def _sample(path: str) -> bool:
    return bool({"test", "tests", "fixtures", "testdata", "__tests__"} & set(path.split("/")[:-1]))


class Resolver:
    def __init__(self, paths):
        self.paths = set(paths)
        self.by_base = {}
        for p in paths:
            self.by_base.setdefault(p.rsplit("/", 1)[-1], []).append(p)

    def __call__(self, s: str):
        s = s.strip()
        if not (3 < len(s) < 200) or not FILE_LIKE.match(s):
            return None
        s = s[2:] if s.startswith("./") else s.lstrip("/")
        if s in self.paths:
            return s
        cands = [p for p in self.by_base.get(s.rsplit("/", 1)[-1], []) if p.endswith("/" + s) or p == s]
        return cands[0] if len(cands) == 1 else None


def python_strings(graph: Graph, repo: Path) -> dict:
    """{node id: set of strings}: per function or class its own strings, else the file's."""
    out = {}
    for p in python.files(repo):
        rel = p.relative_to(repo).as_posix()
        try:
            tree = ast.parse(p.read_text(encoding="utf-8", errors="replace"))
        except (SyntaxError, ValueError):
            continue
        fid = "file:" + rel

        todo = [(tree, "")]  # a stack, not recursion: generated code can be very deep
        while todo:
            node, qual = todo.pop()
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    todo.append((child, (qual + "." if qual else "") + child.name))
                elif isinstance(child, ast.Expr) and isinstance(child.value, ast.Constant):
                    continue  # a docstring or a bare string: no code uses it
                elif isinstance(child, ast.Constant):
                    if isinstance(child.value, str):
                        nid = f"py:{rel}:{qual}" if qual else fid
                        out.setdefault(nid if nid in graph.nodes else fid, set()).add(child.value)
                else:
                    todo.append((child, qual))
    return out


def link(graph: Graph, repo: Path, log=print) -> None:
    resolve = Resolver(files_mod.tracked(repo))
    refs = dict(graph.refs)
    for nid, strings in python_strings(graph, repo).items():
        refs.setdefault(nid, set()).update(strings)
    before = len(graph.edges)
    for nid, strings in refs.items():
        own = graph.nodes[nid].file if nid in graph.nodes else ""
        for s in strings:
            target = resolve(s)
            # A fixture is sample data: only tests mean it when they say "Cargo.toml".
            if target and target != own and (not _sample(target) or _sample(own)):
                graph.link(nid, "file:" + target, "uses", "name")
    if len(graph.edges) > before:
        log(f"  loads: {len(graph.edges) - before} links from code to files it names")
