#!/usr/bin/env python3
"""Compact context brief for one ticket: git state, the code the ticket is about, and
the branches that touch it. Reads the ticket text on stdin.

    echo "<title and description>" | codegraph prime [--repo PATH|NAME] [--key ASP] [--project P] [--branch NAME]

Uses the codegraph cache (builds it once if missing, ~20 s). Output stays small:
one fact per line, the symbols that match best (see rank.py), no file bodies.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from collections import Counter
from pathlib import Path

from . import branches as br
from . import rank, repos
from .graph import Graph, cached
from .query import Q, handle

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


SYMBOLS, FILES, DETAIL = 16, 6, 6  # measured with bench/prime.py: more finds little more


def pick(q: Q, text: str, repo: str, limit: int = SYMBOLS):
    """(nodes, {id: words that led to it}): the code a ticket is about, best first, and then
    files that match without a symbol in that list. bench/prime.py measures it."""
    title, _, rest = text.strip().partition("\n")
    found = rank.rank(q.g, q.base_dir, title, rest, STOP | {repo.lower()})
    picked = [n for _, n, _ in found if n.kind != "file"][:limit]
    seen = {n.file for n in picked}
    for _, n, _ in found:
        if n.file not in seen and len(picked) < limit + FILES and "file:" + n.file in q.g.nodes:
            seen.add(n.file)
            picked.append(q.g.nodes["file:" + n.file])
    return picked, {n.id: words for _, n, words in found}


def show(q: Q, picked: list, why: dict) -> None:
    """Prints what was picked; the best ones with who uses them and what they use."""
    g = q.g
    if not picked:
        print("no matching symbols: the ticket may be about new code; use `find` with other words")
    symbols, files = [n for n in picked if n.kind != "file"], [n for n in picked if n.kind == "file"]
    for place, n in enumerate(symbols):
        via = ", ".join(why.get(n.id, ()))
        print(f"- {n.name} [{n.kind}] {n.file}:{n.line}-{n.end}" + (f" (via {via})" if via else "")
              + (f" — {n.doc[:90]}" if n.doc else ""))
        if place >= DETAIL:
            continue
        users = sorted({s for s, _, _ in q.inn[n.id]}, key=lambda s: (g.nodes[s].file, g.nodes[s].line, s))
        uses = sorted({d for d, _, _ in q.out[n.id] if g.nodes[d].kind not in ("module", "field")},
                      key=lambda d: (-len(q.inn[d]), d))
        if users:
            print(f"    used by {len(users)}: " + ", ".join(g.nodes[s].name for s in users[:4]))
        if uses:
            print("    uses: " + ", ".join(g.nodes[d].name for d in uses[:5]))
    if files:
        print("other files that may be about it: " + ", ".join(n.file for n in files))


def main(argv=None) -> None:
    from .__main__ import locate

    p = argparse.ArgumentParser(prog="codegraph prime")
    p.add_argument("--repo", help="path or registered name")
    p.add_argument("--key", help="ticket prefix, e.g. ASP, to pick the repo from `codegraph repos`")
    p.add_argument("--project", help="the ticket's project, when several repositories share the prefix")
    p.add_argument("--branch", help="branch name the ticket suggests")
    p.add_argument("--symbols", type=int, default=SYMBOLS, help="how many functions and types to name")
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
    best = " ".join(handle(n) for n in picked if n.kind != "file" and not n.file.count(" "))
    first = " ".join(best.split()[:DETAIL]) or "<name or path:line> ..."
    print("next: choose from the list what the ticket really needs; code that it needs can be missing. Several in one call: "
          f"`codegraph node {first} --body`; what a change could break: `codegraph impact <name>`")


if __name__ == "__main__":
    main()
