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
import sys
from pathlib import Path

from . import branches, marteko, python, query, rust
from .graph import Graph

HERE = Path(__file__).parent


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def git(repo, *args) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True,
                          encoding="utf-8", errors="replace").stdout.strip()


def default_base(repo: Path) -> str:
    try:
        return git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD").split("/", 1)[1]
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
    if not shutil.which("rust-analyzer"):
        log("  rust: rust-analyzer not found (rustup component add rust-analyzer); skipped")
        return
    env = dict(os.environ, CARGO_TARGET_DIR=str(cache / "target"))
    out = cache / "rust.scip"
    log("  rust: rust-analyzer scip ...")
    subprocess.run(["rust-analyzer", "scip", ".", "--output", str(out)], cwd=wt, env=env,
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rust.from_scip(graph, str(out))


@adapter("marteko", lambda wt: bool(marteko.files(wt)))
def _marteko(graph, wt, cache, args):
    if not os.environ.get("CODEGRAPH_MARTEKO"):
        server = marteko.find_server(Path(args.repo))
        if server:
            os.environ["CODEGRAPH_MARTEKO"] = server[0]
    marteko.build(graph, wt, use_lsp=not args.no_lsp, log=log)


@adapter("python", lambda wt: bool(python.files(wt)))
def _python(graph, wt, cache, args):
    python.build(graph, wt, log=log)


def locate(repo_arg: str, base_arg=None):
    """(repo root, cache folder, base name, base commit) for a path inside a repository."""
    repo = Path(git(Path(repo_arg).resolve(), "rev-parse", "--show-toplevel"))
    base = base_arg or default_base(repo)
    commit = git(repo, "rev-parse", base)
    key = hashlib.sha1(str(repo).encode()).hexdigest()[:8]
    cache = Path(os.environ.get("CODEGRAPH_CACHE", Path.home() / ".cache" / "codegraph")) / f"{repo.name}-{key}"
    cache.mkdir(parents=True, exist_ok=True)
    return repo, cache, base, commit


USAGE = """codegraph [repo] [--base B] [--open]   build the graph page for a repository
codegraph overview | find | node | impact | branch ...   compact answers (see `codegraph find -h`)
codegraph prime [--key ASP] < ticket.txt                 a short brief for one ticket"""


def main() -> None:
    # Always UTF-8, also on Windows, where a pipe gets the old code page: the output is read
    # by tools and AI models. A Windows console still shows it right (Python writes it as text).
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) > 1 and sys.argv[1] in query.COMMANDS:
        query.run(sys.argv[1:], locate)
        return
    if len(sys.argv) > 1 and sys.argv[1] == "prime":
        from . import prime
        prime.main(sys.argv[2:])
        return
    p = argparse.ArgumentParser(prog="codegraph", usage=USAGE)
    p.add_argument("repo", nargs="?", default=".")
    p.add_argument("--base", help="branch to compare with (default: origin/HEAD, main or master)")
    p.add_argument("--depth", type=int, default=3, help="hops of impact to compute (default 3)")
    p.add_argument("--refresh", action="store_true", help="index the base again, even if cached")
    p.add_argument("--no-lsp", action="store_true", help="link Marteko by name only")
    p.add_argument("--out", help="where to write index.html (default: the cache folder)")
    p.add_argument("--open", action="store_true", help="serve the page on 127.0.0.1 and open it in the browser")
    from . import __version__
    p.add_argument("--version", action="version", version=f"codegraph {__version__}")
    args = p.parse_args()

    repo, cache, base, commit = locate(args.repo, args.base)
    args.repo = str(repo)
    stored = cache / f"graph-{commit[:12]}.json"

    if stored.exists() and not args.refresh:
        log(f"base {base} @ {commit[:7]}: cached graph")
        graph = Graph.load(str(stored))
    else:
        log(f"base {base} @ {commit[:7]}: indexing in a worktree")
        wt = worktree(repo, cache, commit)
        graph = Graph(repo.name, base, commit)
        for name, detect, fn in ADAPTERS:
            if detect(wt):
                fn(graph, wt, cache, args)
        for old in cache.glob("graph-*.json"):
            old.unlink()
        graph.save(str(stored))
    graph.repo, graph.base, graph.commit = repo.name, base, commit

    log("branches: comparing with " + base)
    incoming = branches.overlay(graph, str(repo), base, args.depth)
    data = graph.to_json()
    data["branches"] = incoming
    data["built"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    page = (HERE / "viewer.html").read_text(encoding="utf-8")
    payload = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    page = page.replace("__TITLE__", repo.name).replace("__DATA__", payload)
    out = Path(args.out) if args.out else cache / "index.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8")
    edges = sum(1 for e in graph.edges if e[2] != "contains")
    log(f"{len(graph.nodes)} nodes, {edges} connections, {len(incoming)} branches")
    for b in incoming:
        n = sum(1 for c in b["changed"] if not c.startswith("file:"))
        log(f"  {b['name']}: {n} changed, {len(b['impact'])} affected")
    print(out)
    if args.open:
        serve(out)


def serve(page: Path) -> None:
    """Serves the folder of the page on 127.0.0.1 only: browsers refuse large file:// pages."""
    import functools
    import http.server
    import webbrowser

    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(page.parent))
    handler.log_message = lambda *a: None
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        url = f"http://127.0.0.1:{server.server_address[1]}/{page.name}"
        log(f"open {url} (Ctrl+C to stop)")
        webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
