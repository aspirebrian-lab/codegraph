"""Incoming work: what each branch changes, and what that could affect.

For every branch that is not merged into the base, the changed lines
(`git diff base...branch`) are mapped onto the base graph. A node whose body
holds a changed line is `changed`. Its impact is every node that uses it,
directly or through others, up to a few hops (reverse edges).
What the branch adds is not in the base graph: `added.py` finds it.
"""
from __future__ import annotations

import re
import subprocess
from collections import defaultdict, deque

from . import added

HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def git(repo: str, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                          text=True, encoding="utf-8", errors="replace").stdout


def branches(repo: str, base: str) -> list:
    """Local and remote branches with commits that the base does not have."""
    out = git(repo, "for-each-ref", "--format=%(refname:short)|%(committerdate:iso8601)|%(subject)",
              "refs/heads", "refs/remotes")
    seen, found = set(), []
    for line in out.splitlines():
        name, date, subject = line.split("|", 2)
        short = name.split("/", 1)[1] if name.startswith("origin/") else name
        if short in (base, "HEAD", "origin") or name.endswith("/HEAD") or short in seen:
            continue
        ahead = git(repo, "rev-list", "--count", f"{base}..{name}").strip()
        if ahead == "0":
            continue
        seen.add(short)
        found.append({"name": short, "ref": name, "date": date[:16], "subject": subject,
                      "ahead": int(ahead)})
    return found


def changed_lines(repo: str, base: str, ref: str) -> dict:
    """{file: (removed or edited base lines, added lines in branch, status)}."""
    diff = git(repo, "-c", "core.quotePath=false", "diff", "-U0", "--no-color", "--find-renames", f"{base}...{ref}")
    files, current, header = {}, None, False
    for line in diff.splitlines():
        if line.startswith("diff --git"):
            current, header = None, True
        elif header and line.startswith("--- "):  # in a hunk this is a removed `-- comment`
            old = line[4:].rstrip("\t")  # git ends a name with a space in it with a tab
            current_old = None if old == "/dev/null" else old[2:]
        elif header and line.startswith("+++ "):
            new = line[4:].rstrip("\t")
            path = current_old or (None if new == "/dev/null" else new[2:])
            status = "added" if current_old is None else ("deleted" if new == "/dev/null" else "changed")
            current = files.setdefault(path, [set(), 0, status])
        elif current is not None:
            m = HUNK.match(line)
            if m:
                header = False
                start, count = int(m.group(1)), int(m.group(2) if m.group(2) is not None else 1)
                added = int(m.group(4) if m.group(4) is not None else 1)
                # A pure insertion lands before base line start + 1.
                current[0].update(range(start, start + count) if count else [start + 1])
                current[1] += added
    return files


def impact(edges, start: set, depth: int = 3, branch: bool = False) -> dict:
    """{node: hops} for everything that uses `start`, up to `depth` hops.

    With `branch`, `start` is what a branch changed. A changed file then only reaches the code
    that names it (`"viewer.html"`, found by name): import links into a Python file are exact
    and stay out, else every importer would light up for any edit in it."""
    users, namers = defaultdict(set), defaultdict(set)
    for src, dst, kind, how in edges:
        if kind != "contains":
            users[dst].add(src)
            if how == "name":
                namers[dst].add(src)
    seen = {n: 0 for n in start}
    todo = deque(start)
    while todo:
        n = todo.popleft()
        if seen[n] >= depth:
            continue
        for u in (namers if branch and seen[n] == 0 and n.startswith("file:") else users)[n]:
            if u not in seen:
                seen[u] = seen[n] + 1
                todo.append(u)
    return {n: h for n, h in seen.items() if h > 0}


def shown(changed, graph) -> list:
    """The changed nodes to count and list: symbols, and files where no symbol changed
    (a style sheet, or only the HTML around the scripts)."""
    symbols = {c for c in changed if not c.startswith("file:")}
    inside = {graph.nodes[c].file for c in symbols if c in graph.nodes}
    return sorted(symbols | {c for c in changed if c.startswith("file:") and c[5:] not in inside})


def overlay(graph, repo: str, base: str, depth: int = 3) -> list:
    by_file = defaultdict(list)
    for n in graph.nodes.values():
        if n.kind != "file" and n.line:
            by_file[n.file].append(n)
    result, names = [], added.Names(graph)
    for b in branches(repo, base):
        files = changed_lines(repo, base, b["ref"])
        changed = set()
        for path, (lines, _, status) in files.items():
            if "file:" + path in graph.nodes:
                changed.add("file:" + path)
            for n in by_file.get(path, []):
                if n.kind == "module":
                    continue
                if any(n.line <= l <= n.end for l in lines):
                    changed.add(n.id)
        hit = impact(graph.edges, changed, depth, branch=True)
        b.update({
            "files": [{"path": p, "status": s, "lines": len(l), "added": a,
                       "known": "file:" + p in graph.nodes} for p, (l, a, s) in sorted(files.items())],
            "changed": sorted(changed),
            "shown": shown(changed, graph),
            # New files have no node in the base graph, so they are counted apart.
            "new": sum(1 for p, (_, _, s) in files.items() if s == "added" and not p.startswith(".codegraph/")),
            "impact": hit,
            # What only exists on the branch: its own nodes and links, next to the base graph.
            **added.by_branch(names, repo, base, b),
        })
        result.append(b)
    return result
