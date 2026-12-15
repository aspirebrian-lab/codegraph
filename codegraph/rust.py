"""Rust adapter: rust-analyzer writes a SCIP index; this turns it into graph nodes and edges.

SCIP is a language-neutral format (Sourcegraph), so any SCIP indexer can reuse
`from_scip`: scip-typescript, scip-python, scip-java, scip-dotnet, ...
"""
from __future__ import annotations

import os
import re
import subprocess
from bisect import bisect_right

from . import scip
from .graph import Graph, Node

# SCIP symbol descriptors end with a suffix that tells what they are.
_SKIP_KINDS = {"parameter", "type parameter", "local"}


def _kind(symbol: str) -> str:
    if symbol.startswith("local "):
        return "local"
    if symbol.endswith(")."):
        return "function"
    if symbol.endswith("#"):
        return "type"
    if symbol.endswith("/"):
        return "module"
    if symbol.endswith("!"):
        return "macro"
    if symbol.endswith("]"):
        return "type parameter"
    if symbol.endswith(")"):
        return "parameter"
    if symbol.endswith("."):
        return "field" if "#" in symbol.split(" ", 4)[-1].split("/")[-1] else "const"
    return "other"


def _name(symbol: str) -> str:
    """Readable name: `lang/run().` -> `run()`, `impl#[Server]start().` -> `Server.start()`,
    `impl#[Server][Drop]drop().` -> `Server.drop()`, `Server#child.` -> `Server.child`."""
    if symbol.startswith("local "):
        return symbol
    tail = symbol.split(" ", 4)[-1].rstrip(".")
    m = re.search(r"impl#\[([^\]]+)\](?:\[[^\]]+\])?([^/#]+)$", tail)
    if m:
        return f"{m.group(1)}.{m.group(2)}".replace("()", "") + ("()" if "(" in m.group(2) else "")
    tail = tail.rstrip("/#!")
    parts = re.split(r"[/#]", tail)
    last = parts[-1]
    if "#" in tail and len(parts) > 1 and tail.rfind("#") > tail.rfind("/"):
        last = parts[-2] + "." + last
    return last.split("(")[0] + ("()" if "(" in last else "")


def _package(symbol: str) -> str:
    bits = symbol.split(" ")
    return bits[2] if len(bits) > 3 else ""


def index(repo: str, cache: str) -> str:
    out = os.path.join(cache, "rust.scip")
    subprocess.run(["rust-analyzer", "scip", ".", "--output", out], cwd=repo,
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return out


def from_scip(graph: Graph, path: str, lang: str = "rust") -> None:
    docs = scip.read(path)
    defined = {}  # symbol -> node id
    per_file = []
    # Pass 1: every definition becomes a node, with the range of its body.
    for doc in docs:
        defs = []
        for occ in doc["occurrences"]:
            sym = occ["symbol"]
            kind = _kind(sym)
            if not occ["roles"] & 1 or kind in _SKIP_KINDS or kind == "other":
                continue
            r = occ["enclosing"] or occ["range"]
            sl, sc = r[0], r[1]
            el, ec = (r[2], r[3]) if len(r) == 4 else (r[0], r[2])
            if sym not in defined:
                nid = f"rs:{_package(sym)}:{sym.split(' ', 4)[-1]}"
                defined[sym] = nid
                graph.add(Node(nid, _name(sym), kind, lang,
                               doc["path"], sl + 1, el + 1, group=_package(sym)))
            defs.append((sl, sc, el, ec, defined[sym]))
        per_file.append((doc, defs))
    docs_by_symbol = {}
    for doc in docs:
        for info in doc["symbols"]:
            if info["doc"] and info["symbol"] in defined:
                docs_by_symbol[defined[info["symbol"]]] = info["doc"].strip().split("\n")[0][:200]
    for nid, text in docs_by_symbol.items():
        graph.nodes[nid].doc = text
    # Pass 2: every reference inside a body becomes an edge from that body.
    for doc, defs in per_file:
        fid = graph.file_node(doc["path"], lang, defs and graph.nodes[defs[0][4]].group or "")
        # Sort by start, so only definitions that start before a reference are checked.
        defs.sort()
        starts = [(d[0], d[1]) for d in defs]
        for _, _, _, _, nid in defs:
            if graph.nodes[nid].kind != "module":
                graph.link(fid, nid, "contains")
        for occ in doc["occurrences"]:
            if occ["roles"] & 1:
                continue
            target = defined.get(occ["symbol"])
            if not target:
                continue
            line, col = occ["range"][0], occ["range"][1]
            upto = bisect_right(starts, (line, col))
            owner, size = None, None
            for sl, sc, el, ec, nid in defs[:upto]:
                if (line, col) <= (el, ec) and graph.nodes[nid].kind != "module":
                    s = (el - sl, ec - sc)
                    if size is None or s < size:
                        owner, size = nid, s
            src = owner or fid
            kind = "calls" if graph.nodes[target].kind == "function" else "uses"
            graph.link(src, target, kind, "exact")
