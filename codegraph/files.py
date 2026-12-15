"""Every tracked text file is a node, also in a language without an adapter.

A file that no adapter knows (CSS, YAML, Markdown, SQL, ...) becomes a file node with the
language `files`: a branch that changes it shows it as changed, and code that names it can
link to it (see `loads.py`). Binary files and the status file `.codegraph/` are left out.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from .graph import Graph

LANG = "files"
SKIP_DIRS = {".git", ".codegraph", "node_modules", "__pycache__", ".venv", "venv", "target"}
MAX_BYTES = 2_000_000
# What covers each kind of file, for `coverage`; the rest is `files` (file only).
COVERED = {".py": "python", ".rs": "rust", ".mko": "marteko", ".cs": "csharp",
           ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript", ".jsx": "javascript",
           ".html": "javascript", ".htm": "javascript", ".ts": "typescript", ".tsx": "typescript"}
HOW = {"python": "ast", "rust": "rust-analyzer", "marteko": "language server",
       "javascript": "by name", "typescript": "by name", "csharp": "file only"}
COUNTED = ("by name", "file only")  # not exact: say how many files


def tracked(repo: Path) -> list:
    """Repository-relative paths of the files git tracks, without `.codegraph/` and the like."""
    try:
        out = subprocess.run(["git", "ls-files", "-z"], cwd=repo, check=True,
                             capture_output=True).stdout.decode("utf-8", "replace")
        paths = [p for p in out.split("\0") if p]
    except (subprocess.CalledProcessError, OSError):
        paths = []
        for root, dirs, names in os.walk(repo):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
            paths += [(Path(root) / n).relative_to(repo).as_posix() for n in sorted(names)]
    return sorted(p for p in paths if not set(p.split("/")[:-1]) & SKIP_DIRS)


def is_text(path: Path) -> bool:
    try:
        if path.stat().st_size > MAX_BYTES:
            return False
        with open(path, "rb") as fh:
            return b"\0" not in fh.read(8192)
    except OSError:
        return False


def group_of(rel: str) -> str:
    """The top folder, like the Python package a file is in."""
    return rel.split("/", 1)[0] if "/" in rel else "(root)"


def build(graph: Graph, repo: Path, log=print) -> None:
    added = 0
    for rel in tracked(repo):
        if "file:" + rel in graph.nodes or not is_text(repo / rel):
            continue
        graph.file_node(rel, LANG, group_of(rel))
        added += 1
    log(f"  files: {added} other files (file only)")


def coverage(repo: Path) -> list:
    """One line per language found: what reads it. `python (ast)`, `files (file only, 3 files)`."""
    from . import indexers

    how_now = dict(HOW)
    if indexers.find("scip-dotnet") and indexers.csharp_projects(repo):
        how_now["csharp"] = "scip-dotnet"
    if indexers.find("scip-typescript") and indexers.typescript_projects(repo):
        how_now["typescript"] = "scip-typescript"
    if indexers.find("scip-python"):
        how_now["python"] = "ast, scip-python"
    count, other = {}, 0
    for rel in tracked(repo):
        lang = COVERED.get(os.path.splitext(rel)[1].lower())
        if lang:
            count[lang] = count.get(lang, 0) + 1
        elif is_text(repo / rel):
            other += 1
    lines = []
    for lang in sorted(count):
        how = how_now[lang]
        lines.append(f"{lang} ({how}, {count[lang]} files)" if how in COUNTED else f"{lang} ({how})")
    if other:
        lines.append(f"files (file only, {other} files)")
    return lines
