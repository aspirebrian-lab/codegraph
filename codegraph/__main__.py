"""codegraph: a local code graph with incoming work per branch.

    python3 -m codegraph [repo] [--base main] [--depth 3] [--refresh] [--no-lsp]

Indexes the base branch in its own git worktree (so line numbers match the
diffs), with one adapter per language, then lays every branch that is ahead
of the base over it and writes one self-contained HTML page.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import shutil
import subprocess
import re
import sys
import threading
from pathlib import Path

from . import branches, export, marteko, python, query, repos, rust
from .graph import Graph

HERE = Path(__file__).parent


_progress = threading.local()


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)
    for kept in (getattr(_progress, "lines", None), getattr(_progress, "notes", None)):
        if kept is not None:  # a build started from the start page shows these lines
            kept.append(msg.strip())


def git(repo, *args) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True,
                          encoding="utf-8", errors="replace").stdout.strip()


def default_base(repo: Path) -> str:
    try:
        name = git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD").split("/", 1)[1]
        # The remote's default branch may not exist here yet (a fresh clone of another branch).
        if subprocess.run(["git", "rev-parse", "--verify", "-q", name], cwd=repo,
                          capture_output=True).returncode != 0:
            return "origin/" + name
        return name
    except subprocess.CalledProcessError:
        for name in ("main", "master"):
            if subprocess.run(["git", "rev-parse", "--verify", "-q", name], cwd=repo,
                              capture_output=True).returncode == 0:
                return name
    return "HEAD"


def worktree(repo: Path, cache: Path, commit: str) -> Path:
    """A clean checkout of the base commit, reused between runs."""
    wt = cache / "base"
    if wt.exists() and (wt / ".git").exists():
        git(wt, "checkout", "-q", "--detach", commit)
    else:
        if wt.exists():
            shutil.rmtree(wt)
        git(repo, "worktree", "prune")
        git(repo, "worktree", "add", "-q", "--detach", str(wt), commit)
    return wt


ADAPTERS = []


def adapter(name, detect):
    def wrap(fn):
        ADAPTERS.append((name, detect, fn))
        return fn
    return wrap


@adapter("rust", lambda wt: (wt / "Cargo.toml").exists())
def _rust(graph, wt, cache, args):
    """Each adapter returns True when it indexed with its full tools, so the graph in
    `.codegraph/` can stand in for the ones that could not."""
    if not shutil.which("rust-analyzer"):
        log("  rust: rust-analyzer not found (rustup component add rust-analyzer); skipped")
        return False
    env = dict(os.environ, CARGO_TARGET_DIR=str(cache / "target"))
    out = cache / "rust.scip"
    log("  rust: rust-analyzer scip ...")
    subprocess.run(["rust-analyzer", "scip", ".", "--output", str(out)], cwd=wt, env=env,
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rust.from_scip(graph, str(out))
    return True


@adapter("marteko", lambda wt: bool(marteko.files(wt)))
def _marteko(graph, wt, cache, args):
    if not os.environ.get("CODEGRAPH_MARTEKO"):
        server = marteko.find_server(Path(args.repo))
        if server:
            os.environ["CODEGRAPH_MARTEKO"] = server[0]
    marteko.build(graph, wt, use_lsp=not args.no_lsp, log=log)
    return not args.no_lsp and bool(os.environ.get("CODEGRAPH_MARTEKO"))


@adapter("python", lambda wt: bool(python.files(wt)))
def _python(graph, wt, cache, args):
    python.build(graph, wt, log=log)
    return True


def root_of(repo_arg: str) -> Path:
    """The top folder of a repository, from a path inside it or a name from `codegraph repos`."""
    where = Path(repo_arg)
    if not where.exists():
        entry = repos.named(repo_arg)
        if entry is None:
            sys.exit(f"`{repo_arg}` is no folder and no registered repository (see `codegraph repos`)")
        where = Path(entry["path"])
    try:
        return Path(git(where.resolve(), "rev-parse", "--show-toplevel"))
    except (subprocess.CalledProcessError, OSError):
        sys.exit(f"{where} is not inside a git repository")


def cache_of(repo: Path) -> Path:
    key = hashlib.sha1(str(repo).encode()).hexdigest()[:8]
    return Path(os.environ.get("CODEGRAPH_CACHE", Path.home() / ".cache" / "codegraph")) / f"{repo.name}-{key}"


def locate(repo_arg: str, base_arg=None):
    """(repo root, cache folder, base name, base commit) for a path inside a repository,
    or for a registered name."""
    repo = root_of(repo_arg)
    base = base_arg or default_base(repo)
    commit = git(repo, "rev-parse", base)
    cache = cache_of(repo)
    cache.mkdir(parents=True, exist_ok=True)
    return repo, cache, base, commit


def manage(argv) -> None:
    """codegraph add | remove | repos"""
    p = argparse.ArgumentParser(prog=f"codegraph {argv[0]}")
    if argv[0] == "add":
        p.add_argument("path", nargs="?", default=".")
        p.add_argument("--name", help="short name to use with --repo (default: the folder name)")
        p.add_argument("--key", action="append", default=[], help="ticket prefix, e.g. ASP (repeatable)")
        p.add_argument("--project", action="append", default=[],
                       help="tracker project whose tickets live here, when a prefix is shared (repeatable)")
    elif argv[0] == "remove":
        p.add_argument("name")
    a = p.parse_args(argv[1:])
    try:
        if argv[0] == "add":
            e = repos.add(str(root_of(a.path)), a.name, a.key, a.project)
            print(f"added {e['name']}: {e['path']}" + (f" · keys {', '.join(e['keys'])}" if e["keys"] else "")
                  + (f" · projects {', '.join(e['projects'])}" if e["projects"] else ""))
        elif argv[0] == "remove":
            e = repos.remove(a.name)
            print(f"removed {e['name']} (the repository and its cache stay)")
        else:
            listed = repos.load()
            if not listed:
                print("no repositories yet: `codegraph add <path> [--key ABC]`")
            for e in listed:
                print(describe(e))
    except ValueError as err:
        sys.exit(str(err))


def describe(e: dict) -> str:
    """One line: name, path, keys, base, last indexed commit, incoming branches."""
    head = f"{e['name']}  {e['path']}"
    if e["keys"]:
        head += "  keys " + ",".join(e["keys"]) + (f" ({'; '.join(e['projects'])})" if e["projects"] else "")
    try:
        repo = root_of(e["path"])
    except (subprocess.CalledProcessError, SystemExit, OSError):
        return head + "  · missing"
    base = default_base(repo)
    stored = sorted(cache_of(repo).glob("graph-*.json"), key=lambda f: f.stat().st_mtime)
    indexed = stored[-1].stem[6:13] if stored else "not indexed"
    incoming = len(branches.branches(str(repo), base)) if base != "HEAD" else 0
    return f"{head}  · base {base} · indexed {indexed} · {incoming} incoming branch(es)"


USAGE = """codegraph --open                         the start page: every repository, on 127.0.0.1
codegraph [repo] [--base B] [--open]   build the graph page for a repository
codegraph overview | find | node | impact | branch ...   compact answers (see `codegraph find -h`)
codegraph prime [--key ASP] < ticket.txt                 a short brief for one ticket
codegraph setup [repo] [--storage repo|local] [--scan auto|manual] [--key ABC] [--yes] [--json]   guide a repository in
codegraph doctor                         check every repository in the list
codegraph export [repo]                  write the base's graph into <repo>/.codegraph/ to commit
codegraph add [path] [--key ASP] [--project P] | remove <name> | repos   the list of repositories
  (a registered name works wherever a path does: `codegraph node X --repo marteko`)"""


def main() -> None:
    # Always UTF-8, also on Windows, where a pipe gets the old code page: the output is read
    # by tools and AI models. A Windows console still shows it right (Python writes it as text).
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) > 1 and sys.argv[1] in query.COMMANDS:
        query.run(sys.argv[1:], locate)
        return
    if len(sys.argv) > 1 and sys.argv[1] == "export":
        export_command(sys.argv[2:])
        return
    if len(sys.argv) > 1 and sys.argv[1] in ("add", "remove", "repos"):
        manage(sys.argv[1:])
        return
    if len(sys.argv) > 1 and sys.argv[1] in ("setup", "doctor"):
        from . import setup
        (setup.main if sys.argv[1] == "setup" else setup.doctor)(sys.argv[2:])
        return
    if len(sys.argv) > 1 and sys.argv[1] == "prime":
        from . import prime
        prime.main(sys.argv[2:])
        return
    p = argparse.ArgumentParser(prog="codegraph", usage=USAGE)
    p.add_argument("repo", nargs="?", help="path or registered name (default: this folder; "
                   "with --open and nothing else: the start page of all repositories)")
    p.add_argument("--base", help="branch to compare with (default: origin/HEAD, main or master)")
    p.add_argument("--depth", type=int, default=3, help="hops of impact to compute (default 3)")
    p.add_argument("--refresh", action="store_true", help="index the base again, even if cached")
    p.add_argument("--no-lsp", action="store_true", help="link Marteko by name only")
    p.add_argument("--out", help="where to write index.html (default: the cache folder)")
    p.add_argument("--open", action="store_true", help="serve the page on 127.0.0.1 and open it in the browser")
    p.add_argument("--port", type=int, default=0, help="port for --open (default: any free one)")
    from . import __version__
    p.add_argument("--version", action="version", version=f"codegraph {__version__}")
    args = p.parse_args()

    if args.open and args.out is None:
        from . import server
        server.start(args.repo, args, port=args.port)
        return
    out, _ = build(args.repo or ".", args.base, args.depth, args.refresh, args.no_lsp, args.out)
    print(out)


def changed_since(repo: Path, old: str, new: str):
    """Source files that differ between two commits, `.codegraph/` left out; None if unknown."""
    try:
        out = git(repo, "diff", "--name-only", old, new, "--", ".", f":(exclude){export.FOLDER}")
    except subprocess.CalledProcessError:
        return None
    return [line for line in out.splitlines() if line]


def index_base(repo: Path, cache: Path, base: str, commit: str, args, refresh: bool = False) -> Graph:
    """The graph of the base commit: from `.codegraph/` when no source changed since it was
    exported, else from the language tools, and from `.codegraph/` for a language whose tool
    is missing (without the files changed since)."""
    wt = worktree(repo, cache, commit)
    shipped, meta = export.read(wt)
    changed = changed_since(repo, meta["commit"], commit) if shipped is not None else None
    if shipped is not None and changed == [] and not refresh:
        log(f"base {base} @ {commit[:7]}: from {export.FOLDER}/ (exported at {meta['commit'][:7]})")
        shipped.repo, shipped.base, shipped.commit = repo.name, base, commit
        return shipped

    log(f"base {base} @ {commit[:7]}: indexing in a worktree")
    graph = Graph(repo.name, base, commit)
    short = set()
    for name, detect, fn in ADAPTERS:
        if detect(wt) and not fn(graph, wt, cache, args):
            short.add(name)
    if shipped is not None:
        for lang in sorted(short & {n.lang for n in shipped.nodes.values()}):
            use_shipped(graph, shipped, lang, changed)
            files = {n.file for n in shipped.nodes.values() if n.lang == lang}
            gone = len(files & set(changed or ()))
            left = f", {gone} changed file(s) left out" if gone else ""  # only a real loss is a note
            log(f"  {lang}: from {export.FOLDER}/ (exported at {meta['commit'][:7]}){left}")
    return graph


def use_shipped(graph: Graph, shipped: Graph, lang: str, changed) -> None:
    """Replaces what the adapter found for `lang` with the exported graph, except in the
    files changed since the export, which keep what the adapter found."""
    changed = set(changed or ())
    gone = {i for i, n in graph.nodes.items() if n.lang == lang and n.file not in changed}
    for i in gone:
        del graph.nodes[i]
    for i, n in shipped.nodes.items():
        if n.lang == lang and n.file not in changed:
            graph.nodes.setdefault(i, n)
    graph.edges = {e for e in graph.edges if e[0] in graph.nodes and e[1] in graph.nodes}
    for src, dst, kind, how in shipped.edges:
        if shipped.nodes[src].lang == lang:
            graph.link(src, dst, kind, how)


def export_command(argv) -> None:
    """codegraph export [repo] [--base B]: the graph of the base into <repo>/.codegraph/."""
    p = argparse.ArgumentParser(prog="codegraph export", description=export_command.__doc__)
    p.add_argument("repo", nargs="?", default=".")
    p.add_argument("--base")
    p.add_argument("--refresh", action="store_true", help="index again, even if cached")
    p.add_argument("--no-lsp", action="store_true")
    p.add_argument("--check", action="store_true",
                   help="write nothing; fail when .codegraph/ does not match the code, and say where")
    p.add_argument("--workflow", action="store_true",
                   help="write .github/workflows/codegraph.yml, which keeps .codegraph/ current on GitHub")
    a = p.parse_args(argv)
    if a.workflow:
        from . import workflow
        print(workflow.write(root_of(a.repo)))
        return
    repo, cache, base, commit = locate(a.repo, a.base)
    stored = cache / f"graph-{commit[:12]}.json"
    if stored.exists() and not a.refresh:
        graph = Graph.load(str(stored))
    else:
        graph = index_base(repo, cache, base, commit, argparse.Namespace(repo=str(repo), no_lsp=a.no_lsp), a.refresh)
        graph.save(str(stored))
    graph.repo, graph.base, graph.commit = repo.name, base, commit
    # Committing the export moves the base, but no source changed: keep the commit it names,
    # so exporting again gives no diff.
    meta_file = repo / export.FOLDER / "meta.json"
    if meta_file.exists():
        old = json.loads(meta_file.read_text(encoding="utf-8")).get("commit", "")
        if old and changed_since(repo, old, commit) == []:
            graph.commit = old
    if a.check:
        problems = export.check(graph, repo)
        for line in problems[:40]:
            print(line)
        if len(problems) > 40:
            print(f"... {len(problems) - 40} more")
        print(f"{export.FOLDER}/ is " + ("out of date: run `codegraph export`" if problems else "current")
              + f" (base {base} @ {commit[:7]})")
        sys.exit(1 if problems else 0)
    done = export.write(graph, repo)
    print(f"{repo / export.FOLDER}: {done['files']} files, {done['bytes'] // 1024} KB, "
          f"{done['nodes']} nodes, base {base} @ {commit[:7]}")
    status = git(repo, "status", "--porcelain", "--", export.FOLDER)
    print("changed: commit it so other computers can skip indexing" if status else "no change")


def build(repo_arg: str, base_arg=None, depth: int = 3, refresh: bool = False,
          no_lsp: bool = False, out=None):
    """Indexes the base (or reuses the cache), compares the branches, and writes the page.
    Returns (page path, summary); the summary is also kept as summary.json for the start page."""
    repo, cache, base, commit = locate(repo_arg, base_arg)
    args = argparse.Namespace(repo=str(repo), no_lsp=no_lsp)
    _progress.notes = []
    stored = cache / f"graph-{commit[:12]}.json"

    old_notes = []
    if stored.exists() and not refresh:
        log(f"base {base} @ {commit[:7]}: cached graph")
        graph = Graph.load(str(stored))
        try:  # the notes of the run that indexed this graph still hold
            before = json.loads((cache / "summary.json").read_text(encoding="utf-8"))
            old_notes = before.get("notes", []) if before.get("commit") == commit else []
        except (OSError, ValueError):
            pass
    else:
        graph = index_base(repo, cache, base, commit, args, refresh)
        for old in cache.glob("graph-*.json"):
            old.unlink()
        graph.save(str(stored))
    graph.repo, graph.base, graph.commit = repo.name, base, commit

    log("branches: comparing with " + base)
    incoming = branches.overlay(graph, str(repo), base, depth)
    data = graph.to_json()
    data["branches"] = incoming
    data["built"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    page = (HERE / "viewer.html").read_text(encoding="utf-8")
    payload = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    page = page.replace("__TITLE__", repo.name).replace("__DATA__", payload)
    out = Path(out) if out else cache / "index.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8")
    edges = sum(1 for e in graph.edges if e[2] != "contains")
    log(f"{len(graph.nodes)} nodes, {edges} connections, {len(incoming)} branches")
    summary = {
        "repo": repo.name, "path": str(repo), "base": base, "commit": commit, "built": data["built"],
        "nodes": len(graph.nodes), "connections": edges,
        "languages": sorted({n.lang for n in graph.nodes.values() if n.lang}),
        "branches": [],
        # What the reader should know: a missing tool, a skipped language, a file that failed.
        "notes": old_notes + [n for n in _progress.notes if re.search(r"not found|skipped|failed|error|left out", n, re.I)],
    }
    _progress.notes = None
    for b in incoming:
        n = sum(1 for c in b["changed"] if not c.startswith("file:"))
        log(f"  {b['name']}: {n} changed, {len(b['impact'])} affected")
        summary["branches"].append({"name": b["name"], "changed": n, "affected": len(b["impact"])})
    (cache / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    return out, summary


if __name__ == "__main__":
    main()
