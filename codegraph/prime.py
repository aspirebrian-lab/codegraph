#!/usr/bin/env python3
"""Compact context brief for one ticket: git state, the code the ticket is about, and
the branches that touch it. Reads the ticket text on stdin.

    echo "<title and description>" | codegraph prime [--repo PATH|NAME] [--key ASP] [--project P] [--branch NAME]

Uses the codegraph cache (builds it once if missing, ~20 s). Output stays small:
one fact per line, a handful of symbols, no file bodies.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

from . import branches as br
from . import repos
from .graph import Graph, cached
from .query import Q

STOP = set("""a an the and or of to in on for with without by from at as is are be been it its this that
these those when then than but not no yes so if do does did done can could should would will must may
one two all any each every more most less new old add adds use uses used make makes get set show
shows list lists only also same other there here what which who how why where we you they he she
our your their test tests docs readme ticket todo before after into out up down about like just
find name names returns cannot see lists list every work works using
een de het en of te van in op voor met als is zijn niet wel ook dat die dit""".split())


def git(repo, *args) -> str:
    r = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return r.stdout.strip()


def keywords(text: str) -> list:
    """Code-like words first: `backticked`, paths, CamelCase, snake_case, then plain words."""
    found = Counter()
    for m in re.findall(r"`([^`]{2,80})`", text):
        for part in re.split(r"[\s,()]+", m):
            part = part.strip(".:;")
            if len(part) > 2:
                found[part] += 5
    for m in re.findall(r"[\w./-]+\.(?:rs|mko|py|ts|js|toml|json|cs)\b", text):
        found[m] += 6
    for m in re.findall(r"\b[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]+)+\b", text):
        found[m] += 4
    for m in re.findall(r"\b[a-z0-9]+(?:_[a-z0-9]+)+\b", text):
        found[m] += 4
    for m in re.findall(r"\b[a-zA-Z][a-zA-Z0-9]{3,}\b", text):
        if m.lower() not in STOP:
            found[m.lower()] += 1
    return [k for k, _ in found.most_common(25)]


def words_of(text: str, repo: str) -> list:
    return [w for w in keywords(text) if w.lower() not in (repo.lower(), repo.lower() + "s")]


def pick(q: Q, text: str, repo: str, limit: int = 8):
    """(nodes, {id: word that led to it}): the code a ticket is about. bench/prime.py measures it."""
    picked, why = [], {}
    for w in words_of(text, repo):
        hits = q.resolve(w)
        if not hits and "/" in w:
            hits = [n for n in q.g.nodes.values() if n.kind == "file" and n.file.endswith(w)]
        hits = [h for h in hits if h.kind not in ("module", "field", "const")]
        hits.sort(key=lambda n: (-len(q.inn[n.id]), n.file))
        for h in hits[:2]:
            if h.id not in why and len(picked) < limit:
                picked.append(h)
                why[h.id] = w
    return picked, why


def show(q: Q, picked: list, why: dict) -> None:
    """Prints what was picked, with who uses it and what it uses."""
    g = q.g
    if not picked:
        print("no matching symbols: the ticket may be about new code; use `find` with other words")
    for n in picked:
        users = sorted({s for s, _, _ in q.inn[n.id]}, key=lambda s: (g.nodes[s].file, g.nodes[s].line, s))
        uses = sorted({d for d, _, _ in q.out[n.id] if g.nodes[d].kind not in ("module", "field")},
                      key=lambda d: (-len(q.inn[d]), d))
        span = f"{n.file}:{n.line}-{n.end}" if n.line else n.file
        print(f"- {n.name} [{n.kind}] {span} (via `{why[n.id]}`)" + (f" — {n.doc[:110]}" if n.doc else ""))
        if users:
            print(f"    used by {len(users)}: " + ", ".join(g.nodes[s].name for s in users[:4]))
        if uses:
            print("    uses: " + ", ".join(g.nodes[d].name for d in uses[:5]))
        if n.kind == "file":
            inside = [m.name for m in g.nodes.values() if m.file == n.file and m.kind in ("function", "type", "class")]
            print(f"    defines {len(inside)}: " + ", ".join(inside[:8]))


def main(argv=None) -> None:
    from .__main__ import locate

    p = argparse.ArgumentParser(prog="codegraph prime")
    p.add_argument("--repo", help="path or registered name")
    p.add_argument("--key", help="ticket prefix, e.g. ASP, to pick the repo from `codegraph repos`")
    p.add_argument("--project", help="the ticket's project, when several repositories share the prefix")
    p.add_argument("--branch", help="branch name the ticket suggests")
    p.add_argument("--symbols", type=int, default=8)
    a = p.parse_args(argv)
    text = sys.stdin.read()

    repo = a.repo
    if not repo and a.key:
        try:
            repo = repos.by_key(a.key, a.project)
        except ValueError as err:
            sys.exit(str(err))
    repo = repo or "."
    root, cache, base, commit = locate(repo)

    # ---- git ----
    cur = git(root, "branch", "--show-current") or "(detached)"
    dirty = git(root, "status", "--porcelain").splitlines()
    up = git(root, "rev-list", "--left-right", "--count", f"{cur}...@{{u}}") if cur != "(detached)" else ""
    print(f"## repo {root.name} ({root})")
    print(f"branch {cur}" + (f" · ahead/behind upstream {up.replace(chr(9), '/')}" if up else "")
          + f" · {len(dirty)} uncommitted file(s)" + (f" · base {base} @ {commit[:7]}"))
    for line in dirty[:8]:
        print("  " + line)
    print("recent: " + " | ".join(git(root, "log", "-5", "--format=%h %s").splitlines()))
    if a.branch:
        exists = git(root, "branch", "-a", "--list", f"*{a.branch}*")
        print(f"ticket branch `{a.branch}`: " + ("exists" if exists else "not created yet"))

    # ---- graph ----
    stored = cached(cache, commit)
    if not stored.exists():
        print("(building code graph for the base, once)", file=sys.stderr)
        subprocess.run([sys.executable, "-m", "codegraph", str(root)],
                       check=True, stdout=subprocess.DEVNULL)
    g = Graph.load(str(stored))
    g.base = base
    q = Q(g, str(root), cache / "base", limit=5)

    groups = Counter((n.group or "(root)") for n in g.nodes.values() if n.kind != "file")
    print(f"\n## code ({len(g.nodes)} nodes) groups: " + ", ".join(f"{k} {v}" for k, v in groups.most_common(10)))

    print(f"keywords: {', '.join(words_of(text, root.name)[:12])}")
    picked, why = pick(q, text, root.name, a.symbols)
    show(q, picked, why)

    # ---- branches that touch the same code ----
    files = {n.file for n in picked}
    touching = []
    for b in br.branches(str(root), base):
        changed = br.changed_lines(str(root), base, b["ref"])
        overlap = sorted(files & set(changed))
        if overlap:
            touching.append(f"{b['name']} (+{b['ahead']}): {', '.join(overlap[:4])}")
    print("\n## open branches touching this code: " + ("; ".join(touching) if touching else "none"))
    print("next: `codegraph node <name> --body` for code, `codegraph impact <name>` before changing it")


if __name__ == "__main__":
    main()
