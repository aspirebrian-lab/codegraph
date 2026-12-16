#!/usr/bin/env python3
"""How well does `codegraph prime` pick the code a ticket is about?

Every case in cases.json is a ticket and the `merge` (or single `commit`) that finished it. The repository is indexed
as it was before that merge, prime gets the ticket's text, and its picks are compared with the
functions and types the merge really changed. No AI and no network, so it costs nothing to run
and gives the same numbers every time.

    python3 bench/prime.py [-v] [--min 30] [--repo PATH --cases FILE]

Left out of the count: tests, and code the merge added (prime cannot name what is not there).
The text of a ticket stops before "Done when", which was often filled in with the result.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from codegraph import __main__ as cli  # noqa: E402
from codegraph import branches, loads, prime  # noqa: E402
from codegraph.graph import Graph  # noqa: E402
from codegraph.query import Q  # noqa: E402

LIMIT = prime.SYMBOLS
TEST = re.compile(r"(^|/)(tests?|fixtures|bench)/|(^|/)test_[^/]*$")


def git(repo, *args) -> str:
    return cli.git(repo, *args)


def index(clone: Path, name: str, commit: str, cache: Path) -> Graph:
    """The graph of one commit, without language servers: the same on every computer."""
    git(clone, "checkout", "-q", "--detach", commit)
    graph = Graph(name, "main", commit)
    args = argparse.Namespace(repo=str(clone), no_lsp=True)
    for _, detect, adapter in cli.ADAPTERS:
        if detect(clone):
            adapter(graph, clone, cache, args)
    loads.link(graph, clone, log=cli.log)
    return graph


def changed(graph: Graph, files: dict) -> set:
    """The most specific functions and types that hold a changed line."""
    found = set()
    for path, (lines, _, _) in files.items():
        if TEST.search(path):
            continue
        inside = [n for n in graph.nodes.values() if n.file == path and n.line and n.kind not in ("file", "module")]
        for line in lines:
            hit = [n for n in inside if n.line <= line <= n.end]
            if hit:
                found.add(min(hit, key=lambda n: n.end - n.line).id)
    return found


def span(clone: Path, case: dict):
    """(before, after): the two ends of the branch a merge took in, or of one plain commit."""
    if "commit" in case:
        return git(clone, "rev-parse", case["commit"] + "^"), git(clone, "rev-parse", case["commit"])
    head = git(clone, "rev-parse", case["merge"] + "^2")
    return git(clone, "merge-base", case["merge"] + "^1", head), head


def measure(repo, cases: list, keep=None) -> list:
    """One result per case. Works in a clone of its own: the repository is only read. The
    graphs are kept in the folder `keep`, for a repository that takes long to index."""
    repo, results = Path(repo).resolve(), []
    quiet, cli._progress.quiet = getattr(cli._progress, "quiet", False), True
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) if sys.version_info >= (3, 10) \
                else tempfile.TemporaryDirectory() as tmp:
            clone, cache = Path(tmp) / repo.name, Path(tmp) / "cache"
            cache.mkdir()
            git(repo, "clone", "-q", "--no-checkout", str(repo), str(clone))
            for case in cases:
                base, head = span(clone, case)
                kept = Path(keep) / f"{repo.name}-{base[:12]}.json" if keep else None
                if kept and kept.exists():
                    git(clone, "checkout", "-q", "--detach", base)
                    graph = Graph.load(str(kept))
                    graph.repo = repo.name
                else:
                    graph = index(clone, repo.name, base, cache)
                    if kept:
                        kept.parent.mkdir(parents=True, exist_ok=True)
                        graph.save(str(kept))
                files = branches.changed_lines(str(clone), base, head)
                results.append(score(graph, files, case, clone))
    finally:
        cli._progress.quiet = quiet
    return results


def score(graph: Graph, files: dict, case: dict, code: Path) -> dict:
    q = Q(graph, str(code), code, limit=5)
    picked, why = prime.pick(q, case["title"] + "\n\n" + case["text"], graph.repo, LIMIT)
    with contextlib.redirect_stdout(io.StringIO()) as out:
        prime.show(q, picked, why)
    truth, ids = changed(graph, files), {n.id for n in picked}
    sources = {p for p, (_, _, status) in files.items()
               if status != "added" and "file:" + p in graph.nodes and not TEST.search(p)}

    # What picking without reading the ticket finds: the biggest functions change most often.
    plain = sorted((n for n in graph.nodes.values() if n.kind not in ("file", "module", "field", "const")
                    and not TEST.search(n.file)), key=lambda n: (n.line - n.end, n.id))[:LIMIT]
    near = {other for i in ids for other, _, _ in q.inn[i] + q.out[i]} - ids

    def names(some):
        return sorted(f"{graph.nodes[i].file} {graph.nodes[i].name}" for i in some)
    return {"ticket": case["ticket"], "title": case["title"], "truth": names(truth), "found": names(truth & ids),
            "near": names(truth & near), "plain": len(truth & {n.id for n in plain}), "best": min(len(truth), LIMIT), "missed": names(truth - ids), "picked": len(picked), "wrong": names(ids - truth),
            "files": len(sources), "files_found": len(sources & {n.file for n in picked}),
            "tokens": len(out.getvalue()) // 4}  # about 4 characters per token


def percent(part: int, whole: int) -> str:
    return f"{round(100 * part / whole)}%" if whole else "-"


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--repo", default=str(HERE.parent))
    p.add_argument("--cases", default=str(HERE / "cases.json"))
    p.add_argument("--keep", help="folder to keep the graphs in between runs")
    p.add_argument("--min", type=float, default=0, help="fail when fewer percent of the changed symbols is found")
    p.add_argument("-v", "--verbose", action="store_true", help="name what was missed and what was picked for nothing")
    a = p.parse_args(argv)
    results = measure(a.repo, json.loads(Path(a.cases).read_text(encoding="utf-8")), a.keep)
    print(f"{'ticket':8} {'symbols':>9} {'files':>7} {'right picks':>12} {'tokens':>7}")
    for r in results:
        print(f"{r['ticket']:8} {len(r['found']):>4}/{len(r['truth']):<4} {r['files_found']:>3}/{r['files']:<3} "
              f"{len(r['found']):>7}/{r['picked']:<4} {r['tokens']:>7}  {r['title'][:60]}")
        if a.verbose:
            for label in ("missed", "wrong"):
                print(f"    {label}: " + (", ".join(r[label]) or "none"))

    def total(key):
        return sum(len(r[key]) if isinstance(r[key], list) else r[key] for r in results)
    found, truth = total("found"), total("truth")
    print(f"\nchanged symbols found: {percent(found, truth)} ({found} of {truth})"
          f"\n  possible with {LIMIT} symbols: {percent(total('best'), truth)}"
          f"\n  by size, ticket unread: {percent(total('plain'), truth)}"
          f"\n  one step from a pick:  {percent(total('near'), truth)} more"
          f"\nchanged files found:   {percent(total('files_found'), total('files'))}"
          f"\nright picks:           {percent(found, total('picked'))}"
          f"\ntokens per ticket:     {total('tokens') // max(len(results), 1)}")
    return 1 if truth and 100 * found / truth < a.min else 0


if __name__ == "__main__":
    sys.exit(main())
