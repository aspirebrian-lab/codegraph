"""Compact text answers from the code graph, for an AI model or a terminal.

Every answer is plain text, one fact per line, capped by --limit, so a model
gets the context it needs in as few tokens as possible. A symbol can be named
by its name (`run`, `Server.start`), by `path:line`, or by a fragment; when a
name is ambiguous the answer lists the candidates as `path:line` handles.

    codegraph overview
    codegraph find <term> [--kind function]
    codegraph node <symbol> [<symbol> ...] [--body]
    codegraph impact <symbol> [--depth 2]
    codegraph branch <name> [--depth 2]
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter, defaultdict
from pathlib import Path

from . import added, branches as br
from .graph import Graph, cached

BODY = 400  # lines of one symbol
COMMANDS = ("overview", "find", "node", "impact", "branch")


def handle(n) -> str:
    return f"{n.file}:{n.line}" if n.line else n.file


class Q:
    def __init__(self, graph: Graph, repo: str, base_dir: Path, limit: int):
        self.g, self.repo, self.base_dir, self.limit = graph, repo, base_dir, limit
        self.out, self.inn = defaultdict(list), defaultdict(list)
        for s, d, kind, res in graph.edges:
            if kind != "contains":
                self.out[s].append((d, kind, res))
                self.inn[d].append((s, kind, res))

    # ---- lookup ----
    def resolve(self, text: str):
        nodes = [n for n in self.g.nodes.values()]
        if text in self.g.nodes:
            return [self.g.nodes[text]]
        if ":" in text and text.rsplit(":", 1)[1].isdigit():
            path, line = text.rsplit(":", 1)
            hit = [n for n in nodes if n.file.endswith(path) and n.line == int(line)]
            if hit:
                return hit
            hit = [n for n in nodes if n.file.endswith(path) and n.line <= int(line) <= n.end and n.kind != "module"]
            return sorted(hit, key=lambda n: n.end - n.line)[:1]
        bare = text.rstrip("()")
        exact = [n for n in nodes if n.name.rstrip("()") == bare and n.kind != "file"]
        if exact:
            return exact
        tail = [n for n in nodes if n.name.rstrip("()").endswith("." + bare)]
        if tail:
            return tail
        files = [n for n in nodes if n.kind == "file" and n.file.endswith(text)]
        if files:
            return files
        low = bare.lower()
        return [n for n in nodes if low in n.name.lower() and n.kind != "file"]

    def one(self, text: str):
        found = self.resolve(text)
        if not found:
            print(f"no symbol matches `{text}`. Try: find {text.split('.')[-1].rstrip('()')}")
            return None
        if len(found) > 1:
            print(f"`{text}` matches {len(found)} symbols; pass one handle:")
            for n in sorted(found, key=lambda n: (-len(self.inn[n.id]), n.file))[: self.limit]:
                print(f"  {handle(n)}  {n.name}  {n.kind}  in {len(self.inn[n.id])}")
            return None
        return found[0]

    def short(self, nid: str) -> str:
        n = self.g.nodes[nid]
        return f"{n.name} ({handle(n)})"

    def listing(self, label: str, items: list) -> None:
        shown = items[: self.limit]
        more = f" (+{len(items) - len(shown)} more)" if len(items) > len(shown) else ""
        print(f"{label} ({len(items)}){more}:")
        for line in shown:
            print("  " + line)

    # ---- commands ----
    def overview(self) -> None:
        g = self.g
        print(f"repo {g.repo} · base {g.base} @ {g.commit[:7]}")
        kinds = Counter(n.kind for n in g.nodes.values())
        print("nodes: " + ", ".join(f"{k} {v}" for k, v in kinds.most_common()))
        print(f"edges: {sum(1 for e in g.edges if e[2] != 'contains')} (exact {sum(1 for e in g.edges if e[2] != 'contains' and e[3] == 'exact')})")
        groups = Counter((n.group or "(root)", n.lang) for n in g.nodes.values() if n.kind != "file")
        print("groups:")
        for (grp, lang), c in groups.most_common(self.limit):
            files = len({n.file for n in g.nodes.values() if (n.group or "(root)") == grp})
            print(f"  {grp} [{lang}] {c} symbols, {files} files")
        top = sorted((n for n in g.nodes.values() if n.kind in ("function", "type", "class", "part", "action")),
                     key=lambda n: -len(self.inn[n.id]))[:10]
        print("most used: " + ", ".join(f"{n.name} {len(self.inn[n.id])}" for n in top))
        incoming = br.branches(self.repo, g.base)
        if incoming:
            print("branches ahead of base: " + ", ".join(f"{b['name']} (+{b['ahead']})" for b in incoming))

    def find(self, term: str, kind: str = None) -> None:
        low = term.lower()
        hits = [n for n in self.g.nodes.values() if low in n.name.lower() or (n.kind == "file" and low in n.file.lower())]
        if kind:
            hits = [n for n in hits if n.kind == kind]
        hits.sort(key=lambda n: (n.name.lower() != low, -len(self.inn[n.id]), n.file))
        self.listing(f"matches for `{term}`", [
            f"{n.name}  {n.kind}  {handle(n)}  in {len(self.inn[n.id])} out {len(self.out[n.id])}" for n in hits])

    def node(self, text: str, body: bool = False) -> None:
        n = self.one(text)
        if not n:
            return
        span = f"{n.file}:{n.line}-{n.end}" if n.line else n.file
        print(f"{n.name}  {n.kind} · {n.lang} · {n.group}  {span}")
        if n.doc:
            print("doc: " + n.doc)
        users = sorted({s for s, _, _ in self.inn[n.id]}, key=lambda s: self.g.nodes[s].file)
        uses = sorted({(d, r) for d, _, r in self.out[n.id] if self.g.nodes[d].kind != "module"},
                      key=lambda x: self.g.nodes[x[0]].file)
        self.listing("used by", [self.short(s) for s in users])
        self.listing("uses", [self.short(d) + (" [by name]" if r == "name" else "") for d, r in uses])
        if n.kind == "file":
            inside = sorted((m for m in self.g.nodes.values() if m.file == n.file and m.kind != "file"), key=lambda m: m.line)
            self.listing("defines", [f"{m.name} {m.kind} :{m.line}" for m in inside])
        if body:
            self.body(n)

    def body(self, n) -> None:
        """The code of a symbol, as it is in the commit the graph is of."""
        path = self.base_dir / n.file
        if not n.line or not path.exists():
            return
        text = path.read_text(encoding="utf-8", errors="replace")
        lines = text.split("\n")[n.line - 1: n.end]
        print(f"body ({self.g.base}):")
        now = Path(self.repo) / n.file
        if not now.exists() or now.read_text(encoding="utf-8", errors="replace") != text:
            print(f"({n.file} changed since: these lines are of {self.g.base} @ {self.g.commit[:7]}, read the file to edit it)")
        for i, line in enumerate(lines[:BODY]):
            print(f"{n.line + i:>5} {line}")
        if len(lines) > BODY:
            print(f"  ... {len(lines) - BODY} more lines")

    def bodies(self, names: list) -> None:
        """Only the code of several symbols: what to read before a change, without whole files."""
        done = set()
        for name in names:
            n = self.one(name)
            if n is None or n.id in done:
                continue
            done.add(n.id)
            print(f"{n.name}  {n.kind}  " + (f"{n.file}:{n.line}-{n.end}" if n.line else n.file))
            self.body(n)

    def _hops(self, start: set, depth: int, branch: bool = False):
        hit = br.impact(self.g.edges, start, depth, branch)
        by_hop = defaultdict(lambda: defaultdict(list))
        for nid, h in hit.items():
            m = self.g.nodes[nid]
            by_hop[h][m.file].append(m.name)
        return hit, by_hop

    def _print_hops(self, by_hop) -> None:
        for h in sorted(by_hop):
            files = by_hop[h]
            print(f"hop {h}: {sum(len(v) for v in files.values())} in {len(files)} files")
            for f, names in sorted(files.items(), key=lambda x: -len(x[1]))[: self.limit]:
                shown = ", ".join(sorted(names)[:8]) + (f" +{len(names) - 8}" if len(names) > 8 else "")
                print(f"  {f}: {shown}")

    def impact(self, text: str, depth: int) -> None:
        n = self.one(text)
        if not n:
            return
        hit, by_hop = self._hops({n.id}, depth)
        print(f"changing {n.name} ({handle(n)}) can affect {len(hit)} nodes in "
              f"{len({self.g.nodes[i].file for i in hit})} files within {depth} hops")
        self._print_hops(by_hop)

    def _print_added(self, b: dict) -> None:
        new = added.by_branch(added.Names(self.g), self.repo, self.g.base, b)
        symbols = [n for n in new["nodes"] if n["kind"] != "file"]
        if not symbols:
            return
        name = {**{i: n.name for i, n in self.g.nodes.items()}, **{n["id"]: n["name"] for n in new["nodes"]}}
        uses, users = defaultdict(list), defaultdict(list)
        for src, dst, kind, _ in new["edges"]:
            if kind != "contains":
                uses[src].append(name[dst])
                users[dst].append(name[src])
        print(f"new symbols ({len(symbols)}), links by name:")
        for n in symbols[:self.limit]:
            links = [f"{word} {', '.join(sorted(set(found[n['id']]))[:5])}"
                     for word, found in (("uses", uses), ("used by", users)) if found[n["id"]]]
            print(f"  {n['file']}:{n['line']} {n['name']} [{n['kind']}]" + (" " + " · ".join(links) if links else ""))
        if len(symbols) > self.limit:
            print(f"  ... {len(symbols) - self.limit} more (--limit)")

    def branch(self, name: str, depth: int) -> None:
        options = br.branches(self.repo, self.g.base)
        pick = [b for b in options if b["name"] == name] or [b for b in options if name in b["name"]]
        if len(pick) != 1:
            print(f"branches ahead of {self.g.base}: " + (", ".join(b["name"] for b in options) or "none"))
            return
        b = pick[0]
        files = br.changed_lines(self.repo, self.g.base, b["ref"])
        print(f"{b['name']}: {b['ahead']} commits ahead of {self.g.base}, last {b['date']}: {b['subject']}")
        by_file = defaultdict(list)
        for n in self.g.nodes.values():
            if n.kind not in ("file", "module") and n.line:
                by_file[n.file].append(n)
        changed = set()
        print(f"files ({len(files)}):")
        for path, (lines, added, status) in sorted(files.items()):
            hit = [n for n in by_file.get(path, []) if any(n.line <= l <= n.end for l in lines)]
            # keep the most specific symbol per changed line
            keep = [n for n in hit if not any(o is not n and n.line <= o.line and o.end <= n.end and (o.line, o.end) != (n.line, n.end) for o in hit)]
            changed |= {n.id for n in keep}
            if "file:" + path in self.g.nodes:
                changed.add("file:" + path)
            names = ", ".join(n.name for n in keep[:10]) or ("new file" if status == "added" else "outside symbols")
            print(f"  {path} [{status}, {len(lines)} base lines, +{added}]: {names}")
        self._print_added(b)
        hit, by_hop = self._hops(changed, depth, branch=True)
        print(f"affected: {len(hit)} nodes in {len({self.g.nodes[i].file for i in hit})} files within {depth} hops")
        self._print_hops(by_hop)


def run(argv, locate) -> None:
    p = argparse.ArgumentParser(prog="codegraph", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=COMMANDS)
    p.add_argument("target", nargs="*", help="`node` takes several")
    p.add_argument("--repo", default=".")
    p.add_argument("--base")
    p.add_argument("--depth", type=int, default=2)
    p.add_argument("--limit", type=int, default=15)
    p.add_argument("--kind")
    p.add_argument("--body", action="store_true")
    a = p.parse_args(argv)
    repo, cache, base, commit = locate(a.repo, a.base)
    stored, folder = cached(cache, commit), cache
    if a.base is None and a.command in ("find", "node", "impact"):
        from .__main__ import head_of
        head = head_of(repo, cache)
        if head and cached(head[2], head[1]).exists():  # only of this very commit, never an older one
            print(f"(branch {head[0]} @ {head[1][:7]}; for the base: --base {base})")
            base, folder = head[0], head[2]
            stored = cached(folder, head[1])
        elif head:
            print(f"(base {base}; branch {head[0]} is not scanned yet: `codegraph refresh` does it)")
    if not stored.exists():
        print(f"no graph for {base} @ {commit[:7]} yet: run `codegraph {repo}` first (takes ~1 min)")
        sys.exit(1)
    g = Graph.load(str(stored))
    g.base = base
    q = Q(g, str(repo), folder / "base", a.limit)
    if a.command == "overview":
        q.overview()
    elif not a.target:
        print(f"{a.command} needs a target")
    elif len(a.target) > 1 and a.command != "node":
        p.error(f"{a.command} takes one target (quote it when it has spaces)")
    elif len(a.target) > 1 and a.body:
        q.bodies(a.target)
    elif a.command == "find":
        q.find(a.target[0], a.kind)
    elif a.command == "node":
        for target in a.target:
            q.node(target, a.body)
    elif a.command == "impact":
        q.impact(a.target[0], a.depth)
    elif a.command == "branch":
        q.branch(a.target[0], a.depth)
