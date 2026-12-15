"""`codegraph --open`: one small web server on 127.0.0.1 for the start page and every graph.

    /                    the start page: one card per repository
    /r/<name>/           the graph page of one repository
    /api/repos           the cards as JSON
    POST /api/index/<n>  index a repository in the background
    /api/job/<name>      its progress

Only 127.0.0.1 is used. Requests must name that host (no DNS rebinding), and POST requests
must carry an X-Codegraph header, which a page on another site cannot send.
"""
from __future__ import annotations

import http.server
import json
import subprocess
import threading
import webbrowser
from pathlib import Path
from urllib.parse import quote, unquote

from . import __main__ as cli
from . import repos, storage

HERE = Path(__file__).parent


class Jobs:
    """At most one build per repository at a time, with its log lines."""

    def __init__(self):
        self.lock = threading.Lock()
        self.jobs = {}

    def start(self, name: str, path: str, depth: int, no_lsp: bool) -> dict:
        with self.lock:
            job = self.jobs.get(name)
            if job and job["state"] == "running":
                return job
            job = self.jobs[name] = {"state": "running", "lines": []}

        def run():
            cli._progress.lines = job["lines"]
            try:
                cli.refresh(path, depth=depth, no_lsp=no_lsp, force=True)
                job["state"] = "done"
            except BaseException as err:  # noqa: BLE001 - shown on the card, the server goes on
                job["lines"].append(f"failed: {err}")
                job["state"] = "failed"

        threading.Thread(target=run, daemon=True).start()
        return job

    def get(self, name: str):
        return self.jobs.get(name)


def entries(extra: dict) -> dict:
    """name -> path: the registered repositories, plus the one given or this folder."""
    found = {r["name"]: r["path"] for r in repos.load()}
    for name, path in extra.items():
        if name not in found and not any(repos._same(p, path) for p in found.values()):
            found[name] = path
    return found


def card(name: str, path: str, registered: bool, job) -> dict:
    c = {"name": name, "path": path, "registered": registered, "job": job}
    try:
        root = cli.root_of(path)
    except SystemExit:
        c["missing"] = True
        return c
    base = cli.default_base(root)
    try:
        c["head"] = cli.git(root, "rev-parse", base)
    except subprocess.CalledProcessError:
        c["head"] = ""
    c["base"] = base
    entry = repos.for_path(str(root))
    c["storage"] = storage.storage_of(root, entry)
    c["scan"] = storage.scan_of(entry)
    summary = cli.cache_of(root) / "summary.json"
    if summary.exists() and (cli.cache_of(root) / "index.html").exists():
        c["summary"] = json.loads(summary.read_text(encoding="utf-8"))
        c["stale"] = c["summary"].get("commit") != c["head"]
    return c


def make_handler(state: dict):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _host_ok(self) -> bool:
            host = (self.headers.get("Host") or "").lower()
            return host in (f"127.0.0.1:{state['port']}", f"localhost:{state['port']}")

        def _send(self, code: int, body: bytes, kind: str = "application/json") -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data, code: int = 200) -> None:
            self._send(code, json.dumps(data).encode("utf-8"))

        def _repos(self) -> dict:
            return entries(state["extra"])

        def do_GET(self):
            if not self._host_ok():
                return self._send(403, b"wrong host", "text/plain")
            path = self.path.split("?", 1)[0]
            if path == "/":
                return self._send(200, (HERE / "home.html").read_bytes(), "text/html")
            if path == "/api/repos":
                registered = {r["name"] for r in repos.load()}
                return self._json([card(n, p, n in registered, state["jobs"].get(n))
                                   for n, p in self._repos().items()])
            if path.startswith("/api/job/"):
                return self._json(state["jobs"].get(unquote(path[9:])) or {"state": "none"})
            if path.startswith("/r/"):
                name = unquote(path[3:].split("/", 1)[0])
                where = self._repos().get(name)
                if where is None:
                    return self._send(404, b"no such repository", "text/plain")
                if not path.endswith("/"):
                    self.send_response(301)
                    self.send_header("Location", f"/r/{quote(name)}/")
                    self.end_headers()
                    return
                page = cli.cache_of(cli.root_of(where)) / "index.html"
                if not page.exists():
                    self.send_response(302)
                    self.send_header("Location", "/")
                    self.end_headers()
                    return
                return self._send(200, page.read_bytes(), "text/html")
            self._send(404, b"not found", "text/plain")

        def do_POST(self):
            if not self._host_ok() or self.headers.get("X-Codegraph") != "1":
                return self._send(403, b"refused", "text/plain")
            path = self.path.split("?", 1)[0]
            if path.startswith("/api/index/"):
                name = unquote(path[11:])
                where = self._repos().get(name)
                if where is None:
                    return self._json({"error": "no such repository"}, 404)
                a = state["args"]
                return self._json(state["jobs"].start(name, where, a.depth, a.no_lsp))
            self._send(404, b"not found", "text/plain")

    return Handler


def start(repo_arg, args, port: int = 0, open_browser: bool = True, ready=None, here: str = ".") -> None:
    """Serves until Ctrl+C. With a repository: builds it first and opens its graph.
    Without one, the repository around `here` is listed too."""
    extra, first = {}, "/"
    root = cli.root_of(repo_arg) if repo_arg else (cli.root_of(here) if _in_git(here) else None)
    if root is not None:
        known = next((r["name"] for r in repos.load() if repos._same(r["path"], str(root))), None)
        name = known or root.name
        extra[name] = str(root)
        if repo_arg:
            cli.build(str(root), args.base, args.depth, args.refresh, args.no_lsp)
            first = f"/r/{quote(name)}/"
    state = {"extra": extra, "args": args, "jobs": Jobs(), "port": 0}
    with http.server.ThreadingHTTPServer(("127.0.0.1", port), make_handler(state)) as server:
        state["port"] = server.server_address[1]
        url = f"http://127.0.0.1:{state['port']}{first}"
        cli.log(f"open {url} (Ctrl+C to stop)")
        if ready:
            ready(server, url)
        if open_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


def _in_git(here: str) -> bool:
    return subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=here, capture_output=True).returncode == 0
