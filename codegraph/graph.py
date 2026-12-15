"""The shared graph model. Every language adapter fills the same structure.

A node is a symbol (function, method, type, module, ...) or a file.
An edge says that one node uses another: `calls`, `uses` or `contains`.
Each edge records how it was found: `exact` (compiler or language server)
or `name` (matched by name only), so the viewer can tell them apart.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, asdict


# What the adapters put in a graph. Raise it when they find more, so graphs made before are
# built again: 2 = file nodes for every text file, JavaScript, links to the files code names;
# 3 = C#, TypeScript and Python with their SCIP indexers.
READS = 3


def cached(cache, commit: str):
    """The graph of one commit in a repository's cache folder."""
    return cache / f"graph{READS}-{commit[:12]}.json"


@dataclass
class Node:
    id: str
    name: str
    kind: str          # function, method, type, trait, module, macro, const, file, ...
    lang: str          # rust, marteko, ...
    file: str          # repository-relative path
    line: int = 0      # first line of the body, 1-based
    end: int = 0       # last line of the body, 1-based
    doc: str = ""
    group: str = ""    # crate, package or folder: used for clustering


@dataclass
class Graph:
    repo: str = ""
    base: str = ""
    commit: str = ""
    nodes: dict = field(default_factory=dict)
    edges: set = field(default_factory=set)   # (src, dst, kind, resolution)
    # Strings that adapters found in code, per node: `loads.link` turns the ones that name a
    # file of the repository into links. Not saved.
    refs: dict = field(default_factory=dict, repr=False, compare=False)

    def add(self, node: Node) -> None:
        self.nodes.setdefault(node.id, node)

    def link(self, src: str, dst: str, kind: str, resolution: str = "exact") -> None:
        if src != dst and src in self.nodes and dst in self.nodes:
            self.edges.add((src, dst, kind, resolution))

    def file_node(self, path: str, lang: str, group: str) -> str:
        fid = "file:" + path
        self.add(Node(fid, path.rsplit("/", 1)[-1], "file", lang, path, group=group))
        return fid

    def to_json(self) -> dict:
        return {
            "repo": self.repo,
            "base": self.base,
            "commit": self.commit,
            "nodes": [asdict(n) for n in self.nodes.values()],
            "edges": sorted(self.edges),
        }

    def save(self, path: str) -> None:
        part = f"{path}.{os.getpid()}"  # whole or not at all: another process may be reading it
        with open(part, "w", encoding="utf-8") as fh:
            json.dump(self.to_json(), fh)
        try:
            os.replace(part, path)
        except PermissionError:  # Windows, while another process has it open
            os.unlink(part)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(self.to_json(), fh)

    @staticmethod
    def load(path: str) -> "Graph":
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        g = Graph(data["repo"], data["base"], data["commit"])
        for n in data["nodes"]:
            g.nodes[n["id"]] = Node(**n)
        g.edges = {tuple(e) for e in data["edges"]}
        return g


def innermost(defs: list, line: int, col: int = 0):
    """The smallest definition whose body holds (line, col). `defs` holds
    (start_line, start_col, end_line, end_col, node_id), lines 0-based."""
    best, size = None, None
    for sl, sc, el, ec, nid in defs:
        if (sl, sc) <= (line, col) <= (el, ec):
            s = (el - sl, ec - sc)
            if size is None or s < size:
                best, size = nid, s
    return best
