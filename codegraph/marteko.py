"""Marteko adapter (.mko files).

Declarations come from the layout of the language: a declaration starts at
the left edge (`type`, `part`, `page`, `class`, `function`, `action`, ...) and
its body runs until the next one. Uses are found by asking `marteko lsp`
where each candidate name is defined (exact). Without a language server, a
capitalised name that matches one declaration is linked by name only.
"""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

from .graph import Graph, Node
from . import lsp

DECLARATION = re.compile(
    r'^(type|part|page|class|function|action|server|test|answer|reference|contract|api|'
    r'settings|database|enum|service|project)\s+(.*?)\s*$')
WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
SKIP_DIRS = {"target", ".marteko", "node_modules", ".git", "dist"}
KIND = {"type": "type", "enum": "type", "class": "class", "part": "part", "page": "page",
        "function": "function", "action": "action", "server": "server", "test": "test",
        "answer": "answer", "reference": "reference", "contract": "contract", "api": "api",
        "settings": "settings", "database": "database", "service": "service",
        "project": "project"}


def files(repo: Path) -> list:
    out = []
    for root, dirs, names in os.walk(repo):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        out += [Path(root) / n for n in names if n.endswith(".mko")]
    return sorted(out)


def _app(path: Path, repo: Path) -> str:
    """The app folder a file belongs to: the nearest folder with Marteko.toml or app.settings."""
    for folder in [path.parent, *path.parent.parents]:
        if (folder / "Marteko.toml").exists() or (folder / "app.settings").exists():
            return folder.relative_to(repo).as_posix() if folder != repo else "."
        if folder == repo:
            break
    return path.parent.relative_to(repo).as_posix()


def _declarations(text: str):
    """(keyword, name, first line, last line), lines 0-based."""
    lines = text.split("\n")
    found = []
    for i, line in enumerate(lines):
        m = DECLARATION.match(line)
        if not m:
            continue
        key, rest = m.groups()
        if key in ("test", "answer"):
            name = rest
        else:
            name = rest.split()[0] if rest.split() else key
        found.append([key, name, i, len(lines) - 1])
    for a, b in zip(found, found[1:]):
        a[3] = b[2] - 1
    for d in found:  # trim trailing blank and comment lines
        while d[3] > d[2] and (not lines[d[3]].strip() or lines[d[3]].lstrip().startswith("//")):
            d[3] -= 1
    return found


def labelled(text: str):
    """The declarations of a file as (keyword, name, label, first line, last line), lines 0-based.
    A function after a class belongs to it: its label is `Class.function`."""
    owner = None
    for key, name, first, last in _declarations(text):
        if key == "class":
            owner = name
        yield key, name, f"{owner}.{name}" if key == "function" and owner else name, first, last


def find_server(repo: Path):
    explicit = os.environ.get("CODEGRAPH_MARTEKO")
    if explicit:
        return [explicit, "lsp"]
    for build in ("release", "debug"):
        for name in ("marteko", "marteko.exe"):
            own = repo / "target" / build / name
            if own.exists():
                return [str(own), "lsp"]
    on_path = shutil.which("marteko")
    return [on_path, "lsp"] if on_path else None


def build(graph: Graph, repo: Path, use_lsp: bool = True, log=print) -> None:
    paths = files(repo)
    if not paths:
        return
    texts, decls, by_line = {}, {}, {}
    names = {}  # (app, name) -> node ids
    for p in paths:
        rel = p.relative_to(repo).as_posix()
        app = _app(p, repo)
        text = p.read_text(encoding="utf-8", errors="replace")
        texts[p] = text
        fid = graph.file_node(rel, "marteko", app)
        decls[p] = []
        for key, name, label, first, last in labelled(text):
            nid = f"mko:{rel}:{first + 1}"
            graph.add(Node(nid, label, KIND[key], "marteko", rel, first + 1, last + 1, group=app))
            graph.link(fid, nid, "contains")
            decls[p].append((first, last, nid))
            names.setdefault((app, name), []).append(nid)
        by_line[rel] = decls[p]

    def owner_of(p, line):
        best = None
        for first, last, nid in decls[p]:
            if first <= line <= last:
                best = nid
        return best

    client = None
    if use_lsp:
        command = find_server(repo)
        if command:
            try:
                client = lsp.Client(command, str(repo))
            except Exception as e:  # noqa: BLE001
                log(f"  marteko lsp did not start ({e}); linking by name only")
        else:
            log("  no `marteko` found (set CODEGRAPH_MARTEKO); linking by name only")
    known = {n for (_, n) in names}
    asked = linked = 0
    for p in paths:
        rel = p.relative_to(repo).as_posix()
        app = _app(p, repo)
        uri = client.open(p, "marteko", texts[p]) if client else None
        for i, line in enumerate(texts[p].split("\n")):
            if line.lstrip().startswith("//"):
                continue
            src = owner_of(p, i) or "file:" + rel
            for m in WORD.finditer(line):
                word = m.group(0)
                if word not in known:
                    continue
                target = None
                if client:
                    asked += 1
                    try:
                        where = client.definition(uri, i, m.start())
                    except Exception:  # noqa: BLE001
                        where = None
                    if where:
                        tpath, tline = where
                        try:
                            trel = Path(tpath).resolve().relative_to(repo.resolve()).as_posix()
                        except ValueError:
                            trel = None
                        for first, last, nid in by_line.get(trel, []):
                            if first == tline or first <= tline <= last and first == tline:
                                target = nid
                        if target is None:
                            for first, last, nid in by_line.get(trel, []):
                                if first <= tline <= last:
                                    target = nid
                    if target:
                        graph.link(src, target, "uses", "exact")
                        linked += 1
                    continue
                candidates = names.get((app, word), [])
                if word[0].isupper() and len(candidates) == 1:
                    graph.link(src, candidates[0], "uses", "name")
                    linked += 1
    if client:
        client.close()
    log(f"  marteko: {len(paths)} files, {asked} names asked, {linked} links")
