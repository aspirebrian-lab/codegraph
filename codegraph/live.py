"""Keeps a graph current: what moved since the last scan, and bringing it up to date.

Shared by the start page (server.Watcher) and `codegraph refresh --auto`, which the hooks of
the Claude Code plugin start after a commit, push, merge or pull and when a session starts."""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import time
import traceback
from pathlib import Path

from . import repos, storage
from .graph import cached

try:
    import fcntl
except ImportError:  # Windows
    import msvcrt
    fcntl = None

WAIT = 30 * 60  # seconds to wait for another scan of the same repository


def fetch(root) -> None:
    """`git fetch`, so work pushed or merged elsewhere shows up. Never asks, never fails."""
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        subprocess.run(["git", "fetch", "--prune", "--quiet"], cwd=root, capture_output=True, timeout=60,
                       stdin=subprocess.DEVNULL, env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))


def scans(root) -> bool:
    return storage.scan_of(repos.for_path(str(root))) == "auto"


def moved(root) -> str:
    """What a scan of now would change: "base" (index again; only with scan auto), "branches"
    (lay them over the last graph: seconds, in every scan mode) or "" (nothing to do, never
    indexed, or in the middle of a merge)."""
    from . import __main__ as cli
    if _busy(root):
        return ""
    cache = cli.cache_of(root)
    try:
        summary = json.loads((cache / "summary.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    head = cli.git(root, "rev-parse", cli.default_base(root))
    # A graph an older codegraph made holds less: with scan auto it is built again.
    old = head != summary["commit"] or not cached(cache, summary["commit"]).exists()
    if old and scans(root):
        return "base"
    return "branches" if cli.refs_of(root) != summary.get("refs") or _old_page(cache) else ""


def _old_page(cache: Path) -> bool:
    """The page was written before this codegraph was installed: it misses what is new in it."""
    try:
        return (cache / "index.html").stat().st_mtime < Path(__file__).with_name("viewer.html").stat().st_mtime
    except OSError:
        return False


def _busy(root) -> bool:
    """Mid-merge or mid-rebase: the branches are in flux, look again later."""
    from . import __main__ as cli
    for marker in ("MERGE_HEAD", "rebase-merge", "rebase-apply"):
        if Path(root, cli.git(root, "rev-parse", "--git-path", marker).strip()).exists():
            return True
    return False


def catch_up(root, depth: int = 3, no_lsp: bool = False) -> None:
    """Fetches and does only what is needed. Prints nothing; the last run is in auto.log in
    the cache folder. A run that finds another one busy waits, then does what is left."""
    from . import __main__ as cli
    root = Path(root)
    cache = cli.cache_of(root)
    if not (cache / "summary.json").exists():
        return  # never indexed: that first scan is for the user to start
    quiet, lines = getattr(cli._progress, "quiet", False), []
    with alone(cache) as mine:
        if not mine:
            return
        cli._progress.quiet, cli._progress.lines = True, lines
        try:
            fetch(root)
            for _ in range(3):  # work may land while this scans
                what = moved(root)
                if what == "base":
                    cli.refresh(str(root), depth=depth, no_lsp=no_lsp)
                elif what == "branches":
                    cli.update_branches(str(root), depth)
                else:
                    break
            if scans(root) and not _busy(root):
                cli.index_head(root, no_lsp)
        except (Exception, SystemExit):  # noqa: BLE001 - nobody is watching: keep it for the log
            lines.append(traceback.format_exc())
        finally:
            cli._progress.quiet, cli._progress.lines = quiet, None
            (cache / "auto.log").write_text("\n".join([time.strftime("%Y-%m-%d %H:%M:%S"), *lines, ""]),
                                            encoding="utf-8")


@contextlib.contextmanager
def alone(cache: Path):
    """One scan per repository at a time, across processes. The system holds the lock, so it is
    gone when its process is, also when that was killed. Yields False when the other scan is
    not done within WAIT seconds."""
    cache, end = Path(cache), time.monotonic() + WAIT
    cache.mkdir(parents=True, exist_ok=True)
    with open(cache / "auto.lock", "a", encoding="utf-8") as f:
        while not (mine := _lock(f)) and time.monotonic() < end:
            time.sleep(0.5)
        try:
            yield mine
        finally:
            if mine and fcntl is None:  # Windows wants it released before the file is closed
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def _lock(f) -> bool:
    try:
        if fcntl:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        return True
    except OSError:
        return False
