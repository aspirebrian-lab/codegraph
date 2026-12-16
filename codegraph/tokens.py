"""How many tokens codegraph gave Claude, and an estimate of what that saved.

    codegraph tokens [repo]               given, whole files, saved: today, last 7 days, in total
    codegraph tokens --reset | --off | --on

Every command that runs inside Claude Code adds one line to tokens.jsonl, next to repos.json:

    {"day": 739601, "repo": "<hash>", "given": 412, "files": {"<hash>": 5120}}

`given` is what the command printed, `files` the size of the files whose code it showed, read
whole. Only numbers and hashes: no code, names, paths or questions. The session is part of a
file's hash, so the same file has one hash within a session and another in the next: that is
how it counts once per session, and why the hash cannot be traced back to a file name.

Counting never makes a command fail: what goes wrong here is dropped.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime
import hashlib
import json
import os
import sys
import time
import uuid
from pathlib import Path

from . import repos

PER_TOKEN = 4  # characters, on average, in code and English text
NOTE = ("An estimate: codegraph does not know whether Claude would have read those files, "
        "or still reads them later.")
PERIODS = (("today", 1), ("last 7 days", 7), ("in total", None))
ROWS = (("given", "Given", "what codegraph printed for Claude"),
        ("whole", "Whole files", "the files whose code it showed, read whole"),
        ("saved", "Saved, at most (estimate)", "whole files minus given"))

_tally = None  # of the command that runs now; None when it is not counted


def estimate(characters: int) -> int:
    return -(-characters // PER_TOKEN)  # rounded up


def store() -> Path:
    return repos.config_file().with_name("tokens.jsonl")


def _switch() -> Path:
    return repos.config_file().with_name("tokens.off")


def is_on() -> bool:
    return not os.path.exists(_switch())


# ---- counting ----
class Tally:
    def __init__(self):
        self.characters, self.root, self.files = 0, None, {}


class Counted:
    """A stream that also counts what is written to it."""

    def __init__(self, stream, tally: Tally):
        self._stream, self._tally = stream, tally

    def write(self, text):
        done = self._stream.write(text)
        self._tally.characters += len(text)
        return done

    def __getattr__(self, name):
        return getattr(self._stream, name)


def _thrown_away(stream) -> bool:
    """Goes to /dev/null: nobody reads it. (On Windows a pipe looks the same as NUL.)"""
    try:
        return os.name != "nt" and os.path.samestat(os.fstat(stream.fileno()), os.stat(os.devnull))
    except (OSError, ValueError, AttributeError):
        return False


def _wanted(argv: list) -> bool:
    """Only inside Claude Code. Not `tokens` itself, and not the web app: that is for a person."""
    try:
        return (bool(os.environ.get("CLAUDECODE") or os.environ.get("CLAUDE_CODE_SESSION_ID"))
                and argv[:1] != ["tokens"] and "--open" not in argv and is_on())
    except Exception:  # noqa: BLE001 - no home folder, for example
        return False


@contextlib.contextmanager
def counting(argv: list):
    """Counts what the command inside prints, and keeps it when the command is done."""
    global _tally
    if not _wanted(argv):
        yield
        return
    tally = _tally = Tally()
    streams = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = (s if _thrown_away(s) else Counted(s, tally) for s in streams)
    try:
        yield
    except SystemExit as stop:
        if isinstance(stop.code, str):  # Python prints it after this
            tally.characters += len(stop.code) + 1
        raise
    finally:
        sys.stdout, sys.stderr = streams
        _tally = None
        with contextlib.suppress(Exception):
            _keep(tally)


def about(root) -> None:
    """The repository that the running command is about."""
    if _tally is not None and _tally.root is None:
        _tally.root = Path(root)


def showed(path: str, text: str) -> None:
    """The running command showed code of this file; `text` is the whole file."""
    if _tally is not None:
        _tally.files.setdefault(path, len(text))


def _hash(*parts) -> str:
    return hashlib.sha256("\0".join(parts).encode("utf-8", "surrogatepass")).hexdigest()[:16]


def repo_key(root) -> str:
    """One per repository: a linked worktree counts for its main repository."""
    if os.path.isfile(os.path.join(root, ".git")):
        from .hook import main_root
        root = main_root(root) or root
    return _hash(os.path.normcase(os.path.realpath(root)))


def _keep(tally: Tally) -> None:
    if not tally.characters and not tally.files:
        return
    repo = repo_key(tally.root) if tally.root else ""
    session = os.environ.get("CLAUDE_CODE_SESSION_ID") or uuid.uuid4().hex
    _append({"day": datetime.date.today().toordinal(), "repo": repo, "given": estimate(tally.characters),
             "files": {_hash(session, repo, path): estimate(size) for path, size in tally.files.items()}})


def _append(record: dict) -> None:
    """One write at the end of the file, so commands at the same time do not lose each other's
    lines. It starts on a new line: an earlier line that was cut off spoils only itself."""
    line = ("\n" + json.dumps(record, separators=(",", ":")) + "\n").encode("ascii")
    path = store()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0), 0o600)
    try:
        with _alone(fd):
            os.write(fd, line)
    finally:
        os.close(fd)


@contextlib.contextmanager
def _alone(fd: int):
    """Windows only: there, going to the end and writing are two steps. Elsewhere O_APPEND does."""
    if os.name != "nt":
        yield
        return
    import msvcrt
    far, end, mine = 1 << 30, time.monotonic() + 2, False  # a byte past the text: reading goes on
    while not mine and time.monotonic() < end:
        os.lseek(fd, far, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            mine = True
        except OSError:
            time.sleep(0.005)
    try:
        yield
    finally:
        if mine:
            os.lseek(fd, far, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


# ---- reading ----
def _number(value) -> bool:
    return type(value) is int and value >= 0


def _records():
    """The lines that can be read; a broken one is passed over."""
    try:
        with open(store(), encoding="utf-8", errors="replace") as lines:
            for line in lines:
                try:
                    r = json.loads(line)
                    if _number(r["day"]) and _number(r["given"]) and all(map(_number, r["files"].values())):
                        yield r["day"], r["repo"], r["given"], r["files"]
                except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
                    pass
    except OSError:
        pass


def totals(root=None) -> dict:
    """{period: {"given", "whole", "saved"}} of one repository, or of everything together.
    A file counts on the day that its session first showed it."""
    key, today = repo_key(root) if root else None, datetime.date.today().toordinal()
    found = {name: {"given": 0, "whole": 0} for name, _ in PERIODS}
    seen = set()
    for day, repo, given, files in _records():
        if key is not None and repo != key:
            continue
        whole = sum(size for name, size in files.items() if name not in seen)
        seen.update(files)
        for name, days in PERIODS:
            if days is None or today - days < day <= today:
                found[name]["given"] += given
                found[name]["whole"] += whole
    for sums in found.values():
        sums["saved"] = sums["whole"] - sums["given"]  # may be below 0: then it cost more than it saved
    return found


def card(root=None) -> dict:
    """What the pages show; `rows` is None when nothing was counted yet."""
    found, on = totals(root), is_on()
    counted = any(found["in total"].values())
    return {"periods": [name for name, _ in PERIODS], "note": NOTE, "on": on,
            "rows": [{"label": label, "about": about, "numbers": [found[name][key] for name, _ in PERIODS]}
                     for key, label, about in ROWS] if counted else None}


# ---- codegraph tokens ----
def main(argv) -> None:
    p = argparse.ArgumentParser(prog="codegraph tokens", description="How many tokens codegraph gave Claude, "
                                "and an estimate of what that saved.")
    p.add_argument("repo", nargs="?", help="path or registered name (default: all repositories together)")
    what = p.add_mutually_exclusive_group()
    what.add_argument("--reset", action="store_true", help="throw away everything counted so far")
    what.add_argument("--off", action="store_true", help="stop counting")
    what.add_argument("--on", action="store_true", help="count again")
    a = p.parse_args(argv)
    if a.repo and (a.reset or a.off or a.on):
        p.error("--reset, --off and --on are for all repositories together")
    try:
        if a.reset:
            store().unlink(missing_ok=True)
            print("the token counts are empty")
        elif a.off:
            _switch().parent.mkdir(parents=True, exist_ok=True)
            _switch().touch()
            print("counting is off; what was counted stays (`codegraph tokens --reset` empties it)")
        elif a.on:
            _switch().unlink(missing_ok=True)
            print("counting is on")
        else:
            _print(a.repo)
    except OSError as err:
        sys.exit(f"cannot change {err.filename}: {err.strerror}")


def _print(repo) -> None:
    from .__main__ import root_of
    root = root_of(repo) if repo else None
    shown = card(root)
    print(f"tokens, {root.name if root else 'all repositories together'}")
    if shown["rows"]:
        print(" " * 26 + "".join(f"{name:>14}" for name in shown["periods"]))
        for row in shown["rows"]:
            print(f"{row['label']:26}" + "".join(f"{n:>14,}" for n in row["numbers"]))
        print(NOTE)
    else:
        print("nothing counted yet: only commands that run inside Claude Code count")
    if not shown["on"]:
        print("counting is off: `codegraph tokens --on`")
