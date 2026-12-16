"""Reads a line coverage report, lcov or Cobertura XML, and says per symbol which lines ran.

    read(path)            what the report says, in its own paths
    match(report, ...)    the same with the paths of the repository, and the paths that have no place
    of_symbol(node, ...)  the lines of one symbol: how many ran, and which never did

    codegraph coverage <report> [--commit <commit>]
    codegraph coverage --branch <name>

The command keeps the result next to the graph, outside the repository, with the git hash of
every file as it was measured: a file that is different in the graph is out of date. Only the
last report is kept. With --branch it lists what a branch changes or adds, least covered first
(`Q.coverage_of_branch`); with a report too, it keeps that one first.

codegraph does not run the tests: coverage.py, cargo-llvm-cov, jest and others write these files.
"""
from __future__ import annotations

import argparse
import json
import os
import posixpath
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .graph import Graph, Node, cached


@dataclass
class Report:
    files: dict                                  # {path as in the report: {line: times it ran}}
    sources: list = field(default_factory=list)  # Cobertura: the folders that the paths start at


@dataclass
class Lines:
    """The measured lines of one symbol."""
    ran: int
    total: int
    missed: list  # [(first, last)]: lines that never ran

    @property
    def percent(self) -> int:
        """Whole percents; 100 only when every line ran, 0 only when none did."""
        return max(1, self.ran * 100 // self.total) if self.ran else 0

    @property
    def never(self) -> str:
        return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in self.missed)

    def __str__(self) -> str:
        return f"coverage {self.percent}%" + (f", never ran: {self.never}" if self.missed else "")


def read(path) -> Report:
    """The report in this file. ValueError when it is neither lcov nor Cobertura."""
    data = Path(path).read_bytes()
    if data.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"<"):
        return _cobertura(data)
    return _lcov(data.decode("utf-8-sig", "replace"))


def _add(files: dict, path: str, line: int, hits: int) -> None:
    """A line can be in a report more than once (per test, per class): it ran if it ran in one."""
    lines = files.setdefault(path, {})
    lines[line] = max(lines.get(line, 0), hits)


def _lcov(text: str) -> Report:
    files, current = {}, None
    for at, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if line.startswith("SF:"):
            current = _clean(line[3:])
            files.setdefault(current, {})
        elif line == "end_of_record":
            current = None
        elif line.startswith("DA:") and current is not None:
            try:
                number, hits = line[3:].split(",")[:2]  # a checksum may follow
                _add(files, current, int(number), int(hits))
            except ValueError:
                raise ValueError(f"line {at} of the lcov report cannot be read: {line}") from None
    if not files:
        raise ValueError("not a coverage report: expected lcov or Cobertura XML")
    return Report(files)


def _cobertura(data: bytes) -> Report:
    try:
        root = ET.fromstring(data.lstrip())
    except ET.ParseError as e:
        raise ValueError(f"the XML report cannot be read: {e}") from None
    if root.tag != "coverage" or root.find("packages") is None:  # Clover also starts with <coverage>
        raise ValueError("not a Cobertura report: expected <coverage> with <packages>")
    files = {}
    for cls in root.iter("class"):
        path = _clean(cls.get("filename") or "")
        files.setdefault(path, {})
        for line in cls.iter("line"):  # of the class, and of its methods
            try:
                _add(files, path, int(line.get("number")), int(line.get("hits")))
            except (TypeError, ValueError):
                raise ValueError(f"a line of {path} in the Cobertura report has no number or hits") from None
    sources = [_clean(s.text) for s in root.iter("source") if s.text and s.text.strip()]
    return Report(files, sources)


def _clean(path: str) -> str:
    return posixpath.normpath(path.strip().replace("\\", "/"))


def match(report: Report, repo, known) -> tuple:
    """({path in the repository: {line: times it ran}}, [paths of the report without a place]).

    `known` are the files of the repository. The report may come from another computer or start
    at another folder, so one change of folder is looked for that fits the most files, and all
    files get that one. A file it does not fit has no place: matching each file by its own name
    would give the `setup.py` of a library to the repository."""
    known = set(known)
    names = {p: [p] + [posixpath.normpath(posixpath.join(s, p)) for s in report.sources] for p in report.files}
    change = _change(names, repo, known)
    found, lost = {}, []
    for path, lines in report.files.items():
        places = {_moved(name, change) for name in names[path]} & known if change else set()
        if len(places) != 1:
            lost.append(path)
            continue
        place = places.pop()
        found.setdefault(place, {})
        for line, hits in lines.items():
            _add(found, place, line, hits)
    return found, sorted(lost)


def _moved(name: str, change: tuple):
    """The name with the folder `old` in front replaced by `new`; None when it is not in `old`."""
    old, new = change
    if old:
        if not name.startswith(old.rstrip("/") + "/"):
            return None
        name = name[len(old.rstrip("/")) + 1:]
    return posixpath.join(new, name)


def _change(names: dict, repo, known: set):
    """(old folder, new folder) that gives the most files a place, or None."""
    for root in {_clean(str(repo)), _clean(str(Path(repo).resolve()))}:
        if any(_moved(n, (root, "")) in known for each in names.values() for n in each):
            return root, ""  # made right here: nothing to guess
    by_name = defaultdict(list)
    for path in known:
        by_name[posixpath.basename(path)].append(path.split("/"))
    votes = Counter()
    for each in names.values():
        fits = set()
        for name in each:
            parts = name.split("/")
            for other in by_name.get(parts[-1], []):
                same = 1
                while same < min(len(parts), len(other)) and parts[-same - 1] == other[-same - 1]:
                    same += 1
                old = "/".join(parts[:-same]) or ("/" if name.startswith("/") else "")
                fits.add((old, "/".join(other[:-same])))
        votes.update(fits)
    # Both folders differ: one file with the same name is too little to go by.
    ranked = sorted(((n, not new, -len(old)), (old, new)) for (old, new), n in votes.items()
                    if n > 1 or not (old and new))
    if not ranked or len(ranked) > 1 and ranked[-1][0] == ranked[-2][0]:
        return None
    return ranked[-1][1]


def of_symbol(node, files: dict):
    """The `Lines` of a symbol (or of a whole file), or None when the report has no line of it:
    that is "no coverage data", not 0%."""
    lines = files.get(node.file, {})
    if node.kind != "file":
        lines = {n: hits for n, hits in lines.items() if node.line <= n <= node.end}
    if not lines:
        return None
    missed, open_ = [], False
    for n in sorted(lines):
        if lines[n] > 0:
            open_ = False
        elif open_:  # lines in between are no code (blank, comment): the report has none of them
            missed[-1] = (missed[-1][0], n)
        else:
            missed.append((n, n))
            open_ = True
    return Lines(sum(h > 0 for h in lines.values()), len(lines), missed)


# ---- kept with the graph ----
KEPT = "coverage.json"


@dataclass
class Kept:
    commit: str   # what was checked out, or the --commit that was given
    files: dict   # {path: {line: times it ran}}
    hashes: dict  # {path: git hash of the measured file}
    trees: dict = field(default_factory=dict, repr=False)  # commit -> {path: git hash}

    def same(self, repo, commit: str, path: str) -> bool:
        """Is this file in `commit` the one that was measured?"""
        if commit not in self.trees:
            self.trees[commit] = _files_of(repo, commit)
        return self.trees[commit].get(path) == self.hashes[path]

    def about(self, node, repo, commit: str) -> tuple:
        """(`Lines` or None, one line of text) on this symbol as it is in `commit`; no text for
        what has no lines at all."""
        if not node.line and node.kind != "file":
            return None, ""
        if node.file not in self.files:
            return None, "no coverage data"
        if not self.same(repo, commit, node.file):
            # Its lines may have moved: a percentage would be of other code.
            return None, f"coverage out of date: {node.file} is not as it was in the report (made at {self.commit[:7]})"
        lines = of_symbol(node, self.files)
        return lines, str(lines or "no coverage data")

    def page(self, graph, incoming: list, repo) -> dict:
        """For the graph page: {node id: [percent, the lines that never ran], or None when out of
        date}. A node without data is left out. What a branch adds is apart: its ids can be the
        same as those of another branch."""
        def look(nodes, commit):
            found = {}
            for n in nodes:
                if n.file in self.files and (n.line or n.kind == "file"):
                    lines, _ = self.about(n, repo, commit)
                    if lines:
                        found[n.id] = [lines.percent, lines.never]
                    elif not self.same(repo, commit, n.file):
                        found[n.id] = None
            return found
        return {"commit": self.commit, "nodes": look(graph.nodes.values(), graph.commit),
                "branches": {b["name"]: look([Node(**n) for n in b["nodes"]], b["ref"]) for b in incoming}}


def save(kept: Kept, cache: Path) -> None:
    path = cache / KEPT
    part = path.with_name(f"{KEPT}.{os.getpid()}")
    part.write_text(json.dumps({"commit": kept.commit, "files": kept.files, "hashes": kept.hashes}), encoding="utf-8")
    os.replace(part, path)


def load(cache: Path):
    """The report that was kept last, or None."""
    try:
        d = json.loads((cache / KEPT).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    return Kept(d["commit"], {p: {int(n): h for n, h in lines.items()} for p, lines in d["files"].items()}, d["hashes"])


def _git(repo, *args, stdin=None, check=True) -> str:
    return subprocess.run(["git", *args], cwd=repo, input=stdin, check=check, capture_output=True, text=True,
                          encoding="utf-8", errors="surrogateescape").stdout


def _files_of(repo: Path, commit: str) -> dict:
    """{path: git hash} of every file in a commit."""
    out = {}
    for entry in _git(repo, "ls-tree", "-r", "-z", commit).split("\0"):
        if entry:
            info, path = entry.split("\t", 1)
            out[path] = info.split()[2]
    return out


def _files_now(repo: Path) -> list:
    """The files on disk, new ones included, without the ignored ones."""
    listed = _git(repo, "ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0")
    return [p for p in set(listed) if p and (repo / p).is_file()]


def main(argv) -> None:
    from .__main__ import root_of

    p = argparse.ArgumentParser(prog="codegraph coverage",
                                description="Reads a coverage report; `codegraph node` then shows it per symbol.")
    p.add_argument("report", nargs="?", help="an lcov or Cobertura XML file")
    p.add_argument("--branch", help="list the symbols that this branch changes or adds, least covered first")
    p.add_argument("--base", help="with --branch: the branch to compare with")
    p.add_argument("--repo", default=".")
    p.add_argument("--commit", help="the commit that was measured (default: the files as they are now)")
    p.add_argument("--limit", type=int, default=15)
    a = p.parse_args(argv)
    if not a.report and not a.branch:
        p.error("needs a report, or --branch")
    if a.commit and not a.report:
        p.error("--commit goes with a report")
    if a.base and not a.branch:
        p.error("--base goes with --branch")
    repo = root_of(a.repo)
    if a.report:
        _keep(repo, a)
    if a.branch:
        _list(repo, a)


def _list(repo: Path, a) -> None:
    from . import query
    from .__main__ import locate

    _, cache, base, commit = locate(str(repo), a.base)
    kept = load(cache)
    if not kept:
        sys.exit("no coverage report yet: run `codegraph coverage <report>` first")
    stored = cached(cache, commit)
    if not stored.exists():
        sys.exit(f"no graph for {base} @ {commit[:7]} yet: run `codegraph {repo}` first (takes ~1 min)")
    g = Graph.load(str(stored))
    g.base = base
    q = query.Q(g, str(repo), cache / "base", a.limit)
    q.coverage = kept
    q.coverage_of_branch(a.branch)


def _keep(repo: Path, a) -> None:
    from .__main__ import _progress, cache_of, update_branches

    commit = _git(repo, "rev-parse", "--verify", "-q", f"{a.commit or 'HEAD'}^{{commit}}", check=False).strip()
    if not commit:
        sys.exit(f"no commit `{a.commit}` in {repo}" if a.commit else f"{repo} has no commit yet")
    try:
        found = read(a.report)
    except (OSError, ValueError) as e:
        sys.exit(f"{a.report}: {e}")
    hashes = _files_of(repo, commit) if a.commit else dict.fromkeys(_files_now(repo))
    files, lost = match(found, repo, hashes)
    if files:
        if not a.commit:
            paths = sorted(files)
            now = _git(repo, "hash-object", "--stdin-paths", stdin="".join(p + "\n" for p in paths)).split()
            hashes = dict(zip(paths, now))
        cache = cache_of(repo)
        cache.mkdir(parents=True, exist_ok=True)
        save(Kept(commit, files, {p: hashes[p] for p in files}), cache)
        total = sum(len(lines) for lines in files.values())
        ran = sum(h > 0 for lines in files.values() for h in lines.values())
        print(f"coverage kept of {len(files)} files: {ran} of {total} lines ran (at {commit[:7]})")
        _progress.quiet = True
        update_branches(str(repo))  # the graph page, when there is one, shows the new report
    if lost:
        print(f"in the report, but not matched to a file of the repository ({len(lost)}):")
        for path in lost[:a.limit]:
            print("  " + path)
        if len(lost) > a.limit:
            print(f"  ... {len(lost) - a.limit} more (--limit)")
    if not files:
        sys.exit("nothing kept: no file of the report was matched")
