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

from . import branches, export, files, indexers, javascript, live, loads, marteko, python, query, report, repos, rust, storage, tokens
from .graph import READS, Graph, cached

HERE = Path(__file__).parent


_progress = threading.local()


def log(msg: str) -> None:
    if not getattr(_progress, "quiet", False):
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
        # A local branch that was never pulled hides merged work: its branches look incoming.
        # When it has no commits of its own, the remote one is the newer truth.
        if _behind(repo, name, "origin/" + name):
            return "origin/" + name
        return name
    except subprocess.CalledProcessError:
        for name in ("main", "master"):
            if subprocess.run(["git", "rev-parse", "--verify", "-q", name], cwd=repo,
                              capture_output=True).returncode == 0:
                return name
    return "HEAD"


def _behind(repo: Path, local: str, remote: str) -> bool:
    """True when `remote` has commits that `local` lacks and `local` has none of its own."""
    try:
        if git(repo, "rev-parse", local) == git(repo, "rev-parse", remote):
            return False
    except subprocess.CalledProcessError:
        return False
    return subprocess.run(["git", "merge-base", "--is-ancestor", local, remote], cwd=repo,
                          capture_output=True).returncode == 0


def worktree(repo: Path, cache: Path, commit: str) -> Path:
    """A clean checkout of the base commit, reused between runs."""
    wt = cache / "base"
    if wt.exists() and (wt / ".git").exists():
        if git(wt, "rev-parse", "HEAD") != commit:  # else another scan may be reading it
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
    analyzer = indexers.find("rust-analyzer")
    if not analyzer:
        log("  rust: rust-analyzer not found (rustup component add rust-analyzer); skipped")
        return False
    env = dict(os.environ, CARGO_TARGET_DIR=str(getattr(args, "target", None) or cache / "target"),
               PATH=os.pathsep.join([os.environ.get("PATH", ""), str(Path(analyzer).parent)]))  # it runs cargo
    out = cache / "rust.scip"
    log("  rust: rust-analyzer scip ...")
    subprocess.run([analyzer, "scip", ".", "--output", str(out)], cwd=wt, env=env,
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
    return not args.no_lsp and indexers.python_links(graph, wt, cache, log=log)


@adapter("csharp", indexers.has_csharp)
def _csharp(graph, wt, cache, args):
    return not args.no_lsp and indexers.csharp(graph, wt, cache, log=log)


@adapter("typescript", lambda wt: bool(indexers.typescript_projects(wt)))
def _typescript(graph, wt, cache, args):
    return not args.no_lsp and indexers.typescript(graph, wt, cache, log=log)


@adapter("javascript", lambda wt: bool(javascript.files(wt)))
def _javascript(graph, wt, cache, args):
    javascript.build(graph, wt, log=log)
    return True


@adapter("files", lambda wt: True)  # last: every file no adapter took becomes a file node
def _files(graph, wt, cache, args):
    files.build(graph, wt, log=log)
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
    tokens.about(repo)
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
        p.add_argument("--storage", choices=storage.STORAGES,
                       help="repo: .codegraph/ in the repository, committed; local: only on this computer")
        p.add_argument("--scan", choices=storage.SCANS, help="auto or manual (default manual)")
    elif argv[0] == "remove":
        p.add_argument("name")
    a = p.parse_args(argv[1:])
    try:
        if argv[0] == "add":
            root = root_of(a.path)
            before = storage.storage_of(root, repos.for_path(str(root)))
            e = repos.add(str(root), a.name, a.key, a.project, a.storage, a.scan)
            print(f"added {e['name']}: {e['path']}" + (f" · keys {', '.join(e['keys'])}" if e["keys"] else "")
                  + (f" · projects {', '.join(e['projects'])}" if e["projects"] else "")
                  + f" · storage {storage.storage_of(root, e)} · scan {storage.scan_of(e)}")
            if a.storage and a.storage != before:
                print("\n".join(storage.move(root, e, a.storage)))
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
    stored = sorted(cache_of(repo).glob(f"graph{READS}-*.json"), key=lambda f: f.stat().st_mtime)
    indexed = stored[-1].stem.split("-")[1][:7] if stored else "not indexed"
    incoming = len(branches.branches(str(repo), base)) if base != "HEAD" else 0
    head += f"  {storage.storage_of(repo, e)}/{storage.scan_of(e)}"
    return f"{head}  · base {base} · indexed {indexed} · {incoming} incoming branch(es)"


USAGE = """codegraph --open                         the start page: every repository, on 127.0.0.1
codegraph [repo] [--base B] [--open]   build the graph page for a repository
codegraph overview | find | node | impact | branch | tests ...   compact answers (see `codegraph find -h`)
codegraph coverage <report> [--commit C]   keep an lcov or Cobertura report; `codegraph node` then shows which lines never ran
codegraph coverage --branch B              what a branch changes or adds, least covered first
codegraph prime [--key ASP] < ticket.txt                 a short brief for one ticket
codegraph tokens [repo] [--reset | --off | --on]         the tokens codegraph gave Claude, and an estimate of what it saved
codegraph offer [--off | --on]                           the symbols of a large file, offered once before Claude reads it whole
codegraph setup [repo] [--storage repo|local] [--scan auto|manual] [--workflow yes|no] [--key ABC] [--yes] [--json]   guide a repository in
codegraph doctor                         check every repository in the list
codegraph claude-md [repo] [--storage S] [--scan M] [--write]   the rules block for CLAUDE.md (diff; --write saves)
codegraph export [repo]                  write the base's graph into <repo>/.codegraph/ to commit
codegraph refresh [repo] [-v] [--offline]   fetch, scan what changed and write the graph to the repository's storage
codegraph add [path] [--key ASP] [--project P] [--storage repo|local] [--scan auto|manual] | remove <name> | repos
                                         the list of repositories (storage: .codegraph/ in the repo, or only here)
  (a registered name works wherever a path does: `codegraph node X --repo marteko`)"""


def main() -> None:
    # Always UTF-8, also on Windows, where a pipe gets the old code page: the output is read
    # by tools and AI models. A Windows console still shows it right (Python writes it as text).
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    with tokens.counting(sys.argv[1:]):
        command()


def command() -> None:
    if len(sys.argv) > 1 and sys.argv[1] in query.COMMANDS:
        query.run(sys.argv[1:], locate)
        return
    if len(sys.argv) > 1 and sys.argv[1] == "export":
        export_command(sys.argv[2:])
        return
    if len(sys.argv) > 1 and sys.argv[1] == "refresh":
        refresh_command(sys.argv[2:])
        return
    if len(sys.argv) > 1 and sys.argv[1] in ("add", "remove", "repos"):
        manage(sys.argv[1:])
        return
    if len(sys.argv) > 1 and sys.argv[1] in ("setup", "doctor"):
        from . import setup
        (setup.main if sys.argv[1] == "setup" else setup.doctor)(sys.argv[2:])
        return
    if len(sys.argv) > 1 and sys.argv[1] == "claude-md":
        from . import claudemd
        claudemd.main(sys.argv[2:])
        return
    if len(sys.argv) > 1 and sys.argv[1] == "coverage":
        report.main(sys.argv[2:])
        return
    if len(sys.argv) > 1 and sys.argv[1] == "prime":
        from . import prime
        prime.main(sys.argv[2:])
        return
    if len(sys.argv) > 1 and sys.argv[1] == "tokens":
        tokens.main(sys.argv[2:])
        return
    if len(sys.argv) > 1 and sys.argv[1] == "offer":
        from . import offer
        offer.command(sys.argv[2:])
        return
    p = argparse.ArgumentParser(prog="codegraph", usage=USAGE)
    p.add_argument("repo", nargs="?", help="path or registered name (default: this folder; "
                   "with --open and nothing else: the start page of all repositories)")
    p.add_argument("--base", help="branch to compare with (default: origin/HEAD, main or master)")
    p.add_argument("--depth", type=int, default=3, help="hops of impact to compute (default 3)")
    p.add_argument("--refresh", action="store_true", help="index the base again, even if cached")
    p.add_argument("--no-lsp", action="store_true", help="skip the Marteko server and the SCIP indexers (faster, links by name)")
    p.add_argument("--out", help="where to write index.html (default: the cache folder)")
    p.add_argument("--open", action="store_true", help="serve the page on 127.0.0.1 and open it in the browser")
    p.add_argument("--port", type=int, default=0, help="port for --open (default: any free one)")
    p.add_argument("--offline", action="store_true", help="with --open: never `git fetch` to see new pushed branches")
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
    entry = repos.for_path(str(repo))
    shipped, meta = storage.read(wt, entry)  # .codegraph/ at the base commit, or the local folder
    where = (f"{export.FOLDER}/" if storage.storage_of(wt, entry) == "repo"
             else str(storage.status_dir(wt, entry)))
    changed = changed_since(repo, meta["commit"], commit) if shipped is not None else None
    if shipped is not None and changed == [] and meta.get("reads", 1) >= READS and not refresh:
        log(f"base {base} @ {commit[:7]}: from {where} (exported at {meta['commit'][:7]})")
        shipped.repo, shipped.base, shipped.commit = repo.name, base, commit
        return shipped

    log(f"base {base} @ {commit[:7]}: indexing in a worktree")
    graph = Graph(repo.name, base, commit)
    short = set()
    for name, detect, fn in ADAPTERS:
        if detect(wt) and not fn(graph, wt, cache, args):
            short.add(name)
    loads.link(graph, wt, log=log)
    if shipped is not None:
        for lang in sorted(short & {n.lang for n in shipped.nodes.values()}):
            use_shipped(graph, shipped, lang, changed)
            files = {n.file for n in shipped.nodes.values() if n.lang == lang}
            gone = len(files & set(changed or ()))
            by_name = lang in ("python", "typescript")  # the adapter read those files without its tool
            left = "" if not gone else (f", {gone} changed file(s) with fewer exact links" if by_name
                                        else f", {gone} changed file(s) left out")  # only a real loss is a note
            log(f"  {lang}: from {where} (exported at {meta['commit'][:7]}){left}")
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
            if i not in graph.nodes or graph.nodes[i].lang == files.LANG:  # no tool: taken as a plain file
                graph.nodes[i] = n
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
    stored = cached(cache, commit)
    if stored.exists() and not a.refresh:
        graph = Graph.load(str(stored))
    else:
        graph = index_base(repo, cache, base, commit, argparse.Namespace(repo=str(repo), no_lsp=a.no_lsp), a.refresh)
        graph.save(str(stored))
    graph.repo, graph.base, graph.commit = repo.name, base, commit
    graph.commit = stable_commit(repo, repo / export.FOLDER, commit)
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
    summary = summarize(repo, graph, base, 3, [] if base == "HEAD" else None)
    summary["commit"] = graph.commit
    entry = dict(repos.for_path(str(repo)) or {}, storage="repo")
    storage.write_status(repo / export.FOLDER, storage.status_md(summary, entry))
    print(f"{repo / export.FOLDER}: {done['files']} files, {done['bytes'] // 1024} KB, "
          f"{done['nodes']} nodes, base {base} @ {commit[:7]}")
    status = git(repo, "status", "--porcelain", "--", export.FOLDER)
    print("changed: commit it so other computers can skip indexing" if status else "no change")


def stable_commit(repo: Path, folder: Path, commit: str) -> str:
    """Committing the export moves the base, but no source changed: keep the commit the stored
    graph names, so scanning again gives no diff."""
    meta_file = Path(folder) / "meta.json"
    if meta_file.exists():
        try:
            old = json.loads(meta_file.read_text(encoding="utf-8")).get("commit", "")
        except ValueError:
            old = ""
        if old and changed_since(repo, old, commit) == []:
            return old
    return commit


def summarize(repo: Path, graph: Graph, base: str, depth: int, incoming=None, built=None) -> dict:
    """What a scan found, for summary.json and STATUS.md: counts, branches, notes."""
    if incoming is None:
        incoming = branches.overlay(graph, str(repo), base, depth)
    edges = sum(1 for e in graph.edges if e[2] != "contains")
    summary = {
        "repo": repo.name, "path": str(repo), "base": base, "commit": graph.commit,
        "built": built or datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "nodes": len(graph.nodes), "connections": edges,
        "languages": sorted({n.lang for n in graph.nodes.values() if n.lang}),
        "branches": [],
        "notes": [],
    }
    for b in incoming:
        n = len(b["shown"])
        log(f"  {b['name']}: {n} changed, {len(b['impact'])} affected" + (f", {b['new']} new file(s)" if b["new"] else ""))
        summary["branches"].append({"name": b["name"], "changed": n, "affected": len(b["impact"]), "new": b["new"]})
    return summary


def refresh(repo_arg: str, base_arg=None, depth: int = 3, force: bool = False, no_lsp: bool = False):
    """Scans the base (build). With storage "local" it writes the graph and STATUS.md to
    ~/.codegraph/<name>/. With storage "repo" the scan stays in the cache: `.codegraph/` is
    committed work, written only by `codegraph export` and the GitHub workflow, so a scan
    never leaves the working tree changed. Returns (summary, entry, folder)."""
    out, summary = build(repo_arg, base_arg, depth, force, no_lsp)
    repo, cache, base, commit = locate(repo_arg, base_arg)
    entry = repos.for_path(str(repo))
    if storage.storage_of(repo, entry) == "repo":
        return summary, entry, storage.status_dir(repo, entry)
    graph = Graph.load(str(cached(cache, commit)))
    graph.repo, graph.base = repo.name, base
    folder = storage.status_dir(repo, entry)
    graph.commit = stable_commit(repo, folder, commit)
    stored = dict(summary, commit=graph.commit)
    storage.write(graph, repo, entry, stored)
    return summary, entry, folder


def refresh_command(argv) -> None:
    """codegraph refresh [repo|name]: fetch, scan what changed, then write the graph to the
    repository's storage. With --auto (the plugin's hooks): no output, and as the scan mode says."""
    p = argparse.ArgumentParser(prog="codegraph refresh", description=refresh_command.__doc__)
    p.add_argument("repo", nargs="?", default=".")
    p.add_argument("--base")
    p.add_argument("--depth", type=int, default=3)
    p.add_argument("--force", action="store_true", help="index again, even if cached")
    p.add_argument("--no-lsp", action="store_true")
    p.add_argument("-v", "--verbose", action="store_true", help="show the progress lines")
    p.add_argument("--offline", action="store_true", help="do not `git fetch` first")
    p.add_argument("--auto", action="store_true",
                   help="say nothing, do only what is needed; scan manual: only the branches")
    a = p.parse_args(argv)
    if a.auto:
        live.catch_up(root_of(a.repo), a.depth, a.no_lsp)
        return
    _progress.quiet = not a.verbose
    root = root_of(a.repo)
    try:
        with live.alone(cache_of(root)):
            if not a.offline:
                live.fetch(root)
            summary, entry, folder = refresh(a.repo, a.base, a.depth, a.force, a.no_lsp)
            index_head(root, a.no_lsp, a.force)
    finally:
        _progress.quiet = False
    repo = Path(summary["path"])
    kind = storage.storage_of(repo, entry)
    notes = len(summary["notes"])
    print(f"{summary['repo']}: {summary['nodes']} nodes, {summary['connections']} connections, "
          f"{len(summary['branches'])} incoming branch(es) · base {summary['base']} @ {summary['commit'][:7]} · "
          f"storage {kind} ({folder})" + (f" · {notes} note(s), see STATUS.md" if notes else "")
          + (" · .codegraph/ unchanged: `codegraph export` updates it" if kind == "repo" else ""))


def head_of(repo: Path, cache: Path):
    """(name, commit, cache folder) of the checked-out branch when it has commits the base
    lacks, else None. Its graph is kept apart from the base's: find, node and impact read it."""
    if subprocess.run(["git", "merge-base", "--is-ancestor", "HEAD", default_base(repo)], cwd=repo,
                      capture_output=True).returncode == 0:
        return None
    try:
        return git(repo, "rev-parse", "--abbrev-ref", "HEAD"), git(repo, "rev-parse", "HEAD"), cache / "head"
    except subprocess.CalledProcessError:  # no commit yet
        return None


def index_head(repo: Path, no_lsp: bool = False, force: bool = False) -> None:
    """Indexes the checked-out branch, unless its last commit already is (force: also then)."""
    found = head_of(repo, cache_of(repo))
    if found is None:
        return
    name, commit, cache = found
    stored = cached(cache, commit)
    if stored.exists() and not force:
        return
    cache.mkdir(parents=True, exist_ok=True)
    args = argparse.Namespace(repo=str(repo), no_lsp=no_lsp, target=cache.parent / "target")
    graph = index_base(repo, cache, name, commit, args, force)
    graph.save(str(stored))
    for old in cache.glob("graph*.json"):
        if old != stored:
            old.unlink(missing_ok=True)


def build(repo_arg: str, base_arg=None, depth: int = 3, refresh: bool = False,
          no_lsp: bool = False, out=None):
    """Indexes the base (or reuses the cache), compares the branches, and writes the page.
    Returns (page path, summary); the summary is also kept as summary.json for the start page."""
    repo, cache, base, commit = locate(repo_arg, base_arg)
    args = argparse.Namespace(repo=str(repo), no_lsp=no_lsp)
    _progress.notes = []
    stored = cached(cache, commit)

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
        for old in cache.glob("graph*.json"):
            if old != stored:  # another scan may have just written or removed it
                old.unlink(missing_ok=True)
        graph.save(str(stored))
    graph.repo, graph.base, graph.commit = repo.name, base, commit

    log("branches: comparing with " + base)
    refs = refs_of(repo)
    incoming = branches.overlay(graph, str(repo), base, depth)
    built = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    out = write_page(repo, graph, incoming, built, built, out or cache / "index.html")
    summary = summarize(repo, graph, base, depth, incoming, built)
    edges = summary["connections"]
    log(f"{len(graph.nodes)} nodes, {edges} connections, {len(incoming)} branches")
    # What the reader should know: a missing tool, a skipped language, a file that failed.
    summary["notes"] = old_notes + [n for n in _progress.notes if re.search(r"not found|skipped|failed|error|left out", n, re.I)]
    summary["updated"], summary["refs"] = built, refs
    _progress.notes = None
    (cache / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    return out, summary


def write_page(repo: Path, graph: Graph, incoming: list, built: str, updated: str, out) -> Path:
    """The self-contained graph page: the base graph with the branches laid over it."""
    data = graph.to_json()
    data["branches"] = incoming
    data["built"], data["updated"] = built, updated
    kept = report.load(cache_of(repo))
    if kept:
        data["coverage"] = kept.page(graph, incoming, repo)
    page = (HERE / "viewer.html").read_text(encoding="utf-8")
    payload = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    page = page.replace("__TITLE__", repo.name).replace("__DATA__", payload)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8")
    return out


def refs_of(repo) -> str:
    """Every branch head, local and fetched: when this changes, the incoming work may have."""
    return git(repo, "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads", "refs/remotes")


def update_branches(repo_arg: str, depth: int = 3) -> bool:
    """Lays the branches of now over the graph that was last built, without indexing: seconds,
    and only the cache changes (never the repository). Branches merged since drop out, new ones
    appear. Each branch counts its own changes (`base...branch`); when the base has moved on
    since the graph was built, lines in files the base changed since may land a little off
    (the card says "base moved"). Returns False when there is no graph to lay them over."""
    repo, cache = root_of(repo_arg), cache_of(root_of(repo_arg))
    try:
        summary = json.loads((cache / "summary.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    stored = cached(cache, summary['commit'])
    if not stored.exists():  # built by an older codegraph: still good to lay branches over
        stored = next(iter(sorted(cache.glob(f"graph*-{summary['commit'][:12]}.json"), reverse=True)), stored)
    if not stored.exists():
        return False
    graph = Graph.load(str(stored))
    base = summary["base"]
    graph.repo, graph.base, graph.commit = repo.name, base, summary["commit"]
    refs = refs_of(repo)
    incoming = branches.overlay(graph, str(repo), base, depth)
    updated = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    write_page(repo, graph, incoming, summary["built"], updated, cache / "index.html")
    fresh = summarize(repo, graph, base, depth, incoming, summary["built"])
    summary.update(branches=fresh["branches"], updated=updated, refs=refs)
    (cache / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    return True


if __name__ == "__main__":
    main()
