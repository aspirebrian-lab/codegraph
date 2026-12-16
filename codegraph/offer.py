"""Offers the symbols of a large code file once, just before Claude reads it whole.

    codegraph offer [--off | --on]

The plugin runs `main` before a read (PreToolUse in hooks/hooks.json): the Read tool, and cat,
head, tail and `sed -n 'a,bp'` in a shell command. For a large piece of a file that the graph
knows, it stops that one call and answers with the symbols and their lines. The same file goes
through after that, for the rest of the session: it is a suggestion, never a ban.

In doubt the read goes through: a command it does not know whole, a file that differs from the
graph, anything that fails, and anything that takes longer than SECONDS. It never builds a graph.

What was offered is kept next to repos.json, as an empty file per offer with hashes for names:
offered/<session>/<file>. Making one is a single step, so calls at the same time cannot spoil it.
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import repos

# More lines than this of one file is a large read. In the sessions of ASP-64 and ASP-66
# (tests/offer_sessions.json) the files above it were read for a few of their symbols, at 2,000 to
# 7,000 tokens each. Below it a file is at most some 1,800 tokens: the list, and asking again,
# would cost a good part of what they can save.
LINES = 150
# Of those lines, at least this part must be inside symbols. Less, and it is mostly something
# the graph does not hold, such as the styles at the top of an HTML page.
INSIDE = 0.5
SECONDS = 3  # then the read goes through
SHOWN = 80  # symbols per file
DAYS = 7  # that a session's offers are kept after its last one
READ_TOOL = 2000  # lines that the Read tool gives when no limit is asked


# ---- what a command reads ----
_DOUBLE = re.compile(r'"((?:[^"\\$`]|\\.|\$(?![\w({?!@*#$-]))*)"', re.S)
_AWAY = re.compile(r"([12&]?)>\s*(/dev/null|&[12])(?=[\s;|&]|$)")
READERS = ("cat", "head", "tail", "sed")
# Commands that only look. Any other one, and the whole command is let through.
LOOKS = {"cat", "head", "tail", "pwd", "echo", "printf", "ls", "wc", "grep", "egrep", "fgrep", "which", "stat",
         "file", "du", "basename", "dirname", "realpath", "true", "false", "test", "cut", "tr", "nl", "diff", "cmp"}
GIT_LOOKS = {"log", "status", "diff", "show", "ls-files", "grep", "blame", "rev-parse"}
GRAPH_LOOKS = {"overview", "find", "node", "impact", "branch", "tests", "repos"}


class Doubt(Exception):
    """It is not sure what the command does."""


class Word(str):
    pattern = False  # has an unquoted * ? or [


def _split(text: str) -> list:
    """The words of a shell command, with its `;`, `&&`, `||` and `|` as ("op", ...) and output
    that goes nowhere as ("away",). Variables, substitutions, blocks, background work, input
    and output files are a Doubt."""
    out, word, pattern, i = [], None, False, 0

    def end():
        nonlocal word, pattern
        if word is not None:
            made = Word(word)
            made.pattern = pattern
            out.append(made)
        word, pattern = None, False

    while i < len(text):
        c = text[i]
        away = _AWAY.match(text, i) if word is None or c == ">" else None
        if away:
            end()
            if away[2] == "/dev/null" and away[1] != "2":
                out.append(("away",))
            i = away.end()
        elif c == "\\":
            if text[i + 1:i + 2] != "\n":
                word = (word or "") + text[i + 1:i + 2]
            i += 2
        elif c == "'":
            close = text.find("'", i + 1)
            if close < 0:
                raise Doubt
            word, i = (word or "") + text[i + 1:close], close + 1
        elif c == '"':
            m = _DOUBLE.match(text, i)
            if not m:
                raise Doubt
            word = (word or "") + re.sub(r'\\([$`"\\\n])', lambda x: x[1].strip("\n"), m[1])
            i = m.end()
        elif c in " \t\r":
            end()
            i += 1
        elif c == "#" and word is None:
            i = text.find("\n", i) if "\n" in text[i:] else len(text)
        elif c in ";\n|&":
            end()
            op = text[i:i + 2] if text[i:i + 2] in ("&&", "||") else c
            if op == "&" or text[i:i + 2] in ("|&", ";;"):
                raise Doubt
            out.append(("op", ";" if op == "\n" else op))
            i += len(op)
        elif c in "$`(){}<>":
            raise Doubt
        else:
            pattern = pattern or c in "*?["
            word = (word or "") + c
            i += 1
    end()
    return out


def _only_looks(name: str, args: list) -> bool:
    if name == "git":
        while args[:1] == ["--no-pager"] or args[:1] == ["-C"]:
            args = args[1 if args[0] == "--no-pager" else 2:]
        return args[:1] != [] and args[0] in GIT_LOOKS and not any(
            a.startswith(("--output", "--ext-diff", "-O", "--open")) for a in args)
    if name == "codegraph":
        return args[:1] != [] and args[0] in GRAPH_LOOKS
    if name == "find":
        return not any(a.startswith(("-exec", "-ok", "-delete", "-fprint", "-fls")) for a in args)
    if name == "rg":
        return not any(a.startswith("--pre") for a in args)
    if name == "sort":
        return not any(a.startswith("--") or a.startswith("-") and "o" in a for a in args)
    return name in LOOKS


def _sed(args: list):
    """(ranges, files) of `sed -n 'a,bp'`; another use of sed is a Doubt: it may write."""
    flags = ""
    while args and re.fullmatch(r"-[nEr]+|--quiet|--silent", args[0]):
        flags, args = flags + args[0].replace("--quiet", "n").replace("--silent", "n"), args[1:]
    if "n" not in flags or not args or any(a.startswith("-") for a in args):
        raise Doubt
    ranges = []
    for part in re.split(r"[;\n]", args[0]):
        m = re.fullmatch(r"\s*(\d+)(?:,(\+?)(\d+|\$))?\s*(p|q)\s*", part)
        if m and m[4] == "p":
            first = int(m[1])
            last = first if m[3] is None else None if m[3] == "$" else int(m[3]) + (first if m[2] else 0)
            ranges.append((first, last if last is None else max(first, last)))
        elif not m and part.strip():
            raise Doubt
    return ranges, args[1:]


def _top(name: str, args: list):
    """(ranges, files) of cat, head or tail; None for a use whose lines are not known."""
    if name == "cat":
        while args and re.fullmatch(r"-[AbeEnstTuv]+|--", args[0]):
            args = args[1:]
        return None if any(a.startswith("-") for a in args) else ([(1, None)], args)
    count = "10"
    m = re.fullmatch(r"(?:-n|--lines=|-)(\+?\d+)", args[0]) if args else None
    if m:
        count, args = m[1], args[1:]
    elif args[:1] == ["-n"] and len(args) > 1:
        count, args = args[1], args[2:]
    if not re.fullmatch(r"\+?\d+", count) or any(a.startswith("-") for a in args):
        return None
    n = int(count)
    if name == "head":
        return [(1, n)], args
    return [(n, None) if count.startswith("+") else (-n, None)], args


def _place(cwd: str, word: str) -> str:
    from .hook import _folder
    return _folder(cwd, word)


def of_command(command: str, cwd: str):
    """What a shell command shows Claude of files: (the first reader in it, [(path, ranges)]).
    A range is (first, last): last None is the end of the file, first below 0 counts from it."""
    lines, before = [[[]]], [";"]  # lists of commands joined by pipes
    for token in _split(command):
        if isinstance(token, tuple) and token[0] == "op":
            if token[1] == "|":
                lines[-1].append([])
            else:
                lines.append([[]])
                before.append(token[1])
        else:
            lines[-1][-1].append(token)
    first, found = None, []
    for op, pipe in zip(before, lines):
        for tokens in pipe:
            words = [t for t in tokens if not isinstance(t, tuple)]
            if not words:
                if tokens or len(pipe) > 1:
                    raise Doubt
                continue
            name, args = words[0], words[1:]
            if name == "cd":
                if len(pipe) > 1 or op == "||" or len(args) != 1 or args[0] == "-" or args[0].pattern:
                    raise Doubt
                cwd = _place(cwd, args[0])
                if not os.path.isdir(cwd):
                    raise Doubt
                continue
            what = _sed(args) if name == "sed" else None
            if name != "sed" and not _only_looks(name, args):
                raise Doubt
            if name not in READERS:
                continue
            first = first or str(name)
            what = what or _top(name, args)
            # Into another command, to nowhere, or only when something failed: not for Claude.
            if what is None or len(pipe) > 1 or len(words) < len(tokens) or op == "||":
                continue
            ranges, files = what
            paths = [p for f in files for p in
                     (sorted(glob.glob(_place(cwd, f))) if f.pattern else [_place(cwd, f)])]
            if name == "sed" and len(paths) > 1:  # it counts on from one file into the next
                continue
            found += [(p, ranges) for p in paths]
    return first, found


def of_event(event: dict):
    """The same for the event of a tool call."""
    given, cwd = event.get("tool_input") or {}, event.get("cwd") or os.getcwd()
    if event.get("tool_name") == "Read":
        first = max(int(given.get("offset") or 1), 1)
        return "read", [(os.path.join(cwd, given["file_path"]),
                         [(first, first + int(given.get("limit") or READ_TOOL) - 1)])]
    return of_command(str(given.get("command", "")), cwd)


# ---- what the graph knows of it ----
def _large(reads: list) -> dict:
    """{real path: the line numbers asked for}, only where those are many."""
    asked = {}
    for path, ranges in reads:
        asked.setdefault(os.path.realpath(path), []).extend(ranges)
    out = {}
    for path, ranges in asked.items():
        from .files import MAX_BYTES
        if not os.path.isfile(path) or os.path.getsize(path) > MAX_BYTES:
            continue
        with open(path, "rb") as fh:
            data = fh.read()
        total = data.count(b"\n") + (not data.endswith(b"\n"))
        lines = set()
        for first, last in ranges:
            first = first if first > 0 else max(total + first + 1, 1)
            lines.update(range(first, min(total if last is None else last, total) + 1))
        if len(lines) > LINES:
            out[path] = lines
    return out


def _top_folder(path: str):
    for folder in Path(path).parents:
        if (folder / ".git").exists():
            return folder
    return None


def _graph(root: Path):
    """(commit, nodes) of the graph that `codegraph node` reads now, or None."""
    from . import __main__ as cli
    from .graph import cached
    cache = cli.cache_of(root)
    if not cache.is_dir():
        return None
    head = cli.head_of(root, cache)
    commit, stored = (head[1], cached(head[2], head[1])) if head else (None, None)
    if not head or not stored.exists():
        commit = cli.git(root, "rev-parse", cli.default_base(root))
        stored = cached(cache, commit)
    if not stored.exists():
        return None
    return commit, json.loads(stored.read_text(encoding="utf-8"))["nodes"]


def _changed(top: Path, commit: str, names: list) -> set:
    """Those of the files that are not as the commit has them."""
    out = subprocess.run(["git", "--literal-pathspecs", "diff", "--name-only", "--no-renames", "-z", commit, "--",
                          *names], cwd=top, check=True, capture_output=True, stdin=subprocess.DEVNULL,
                         env=dict(os.environ, GIT_OPTIONAL_LOCKS="0")).stdout
    return set(out.decode("utf-8", "replace").split("\0"))


def known(large: dict) -> list:
    """[(path, its name in the repository, lines asked, symbols, repository entry)] of the files
    whose large piece the graph can replace."""
    by_top = {}
    for path in large:
        by_top.setdefault(_top_folder(path), []).append(path)
    out = []
    for top, paths in by_top.items():
        if top is None:
            continue
        root = top
        if (top / ".git").is_file():  # a linked worktree has the graph of its main repository
            from .hook import main_root
            root = main_root(top) or top
        entry = repos.for_path(str(root))
        graph = _graph(root) if entry else None
        if graph is None:
            continue
        commit, nodes = graph
        names = {Path(p).relative_to(top).as_posix(): p for p in paths}
        symbols = {}
        for n in nodes:
            if n["file"] in names and n["kind"] not in ("file", "module") and n["line"]:
                symbols.setdefault(n["file"], []).append(n)
        good = []
        for name, all_of_it in symbols.items():
            lines = large[names[name]]
            here = [n for n in all_of_it if not lines.isdisjoint(range(n["line"], n["end"] + 1))]
            inside = lines & set().union(*(range(n["line"], n["end"] + 1) for n in here))
            if len(inside) >= INSIDE * len(lines):
                good.append((names[name], name, len(lines), sorted(here, key=lambda n: (n["line"], -n["end"])), entry))
        changed = _changed(top, commit, [g[1] for g in good]) if good else ()
        out += [g for g in good if g[1] not in changed]
    return out


# ---- once per file per session ----
def store() -> Path:
    return repos.config_file().with_name("offered")


def _switch() -> Path:
    return repos.config_file().with_name("offer.off")


def is_on() -> bool:
    return not _switch().exists()


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:16]


def _note(session: str, path: str) -> Path:
    return store() / _hash(session) / _hash(os.path.normcase(path))


def _first_time(session: str, path: str) -> bool:
    """Notes the offer; False when it was made before."""
    note = _note(session, path)
    folder = note.parent
    if not folder.is_dir():
        _clear()
        folder.mkdir(parents=True, exist_ok=True)
    try:
        os.close(os.open(note, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        return True
    except FileExistsError:
        return False


def _clear() -> None:
    """Forgets the sessions whose last offer is long ago."""
    if store().is_dir():
        for old in store().iterdir():
            if old.is_dir() and old.stat().st_mtime < time.time() - DAYS * 86400:
                shutil.rmtree(old, ignore_errors=True)


# ---- the answer ----
def text_of(offers: list, cwd: str) -> str:
    out = ["codegraph: nothing was run yet. The graph knows the symbols of "
           + ("this file" if len(offers) == 1 else "these files") + ", so you can read only those you need:"]
    commands = {}
    for _, name, count, symbols, entry in offers:
        out.append(f"{name} ({count} lines asked):")
        out += [f"  {n['line']}-{n['end']} {n['name']} {n['kind']}" for n in symbols[:SHOWN]]
        if len(symbols) > SHOWN:
            out.append(f"  ... {len(symbols) - SHOWN} more")
        commands.setdefault(entry["path"], (entry, []))[1].append(shlex.quote(name) + ":<line>")
    for path, (entry, handles) in commands.items():
        # A folder with the registered name would be taken for a path.
        repo = path if os.path.exists(os.path.join(cwd, entry["name"])) else entry["name"]
        out.append(f"codegraph node {' '.join(handles)} ... --body --repo {shlex.quote(repo)}")
    out.append("Is the whole text needed after all? Make the same call again: it goes through "
               "(this is said once per file per session).")
    return "\n".join(out)


def answer(event: dict, which: str):
    """The text that stops this call, or None to let it through. `which` is the reader that this
    hook was started for: a command with several of them starts several hooks, and one answers."""
    session = event.get("session_id")
    try:
        first, reads = of_event(event)
    except Doubt:
        return None
    if not session or first != which:
        return None
    large = _large([r for r in reads if not _note(session, os.path.realpath(r[0])).exists()])
    offers = [o for o in (known(large) if large else []) if _first_time(session, o[0])]
    if not offers:
        return None
    text = text_of(offers, event.get("cwd") or os.getcwd())
    _count(text, offers[0][4]["path"])
    return text


def _count(text: str, root: str) -> None:
    """The answer is something codegraph gave, so it counts in `codegraph tokens`."""
    from . import tokens
    try:
        if tokens.is_on():
            tally = tokens.Tally()
            tally.characters, tally.root = len(text), root
            tokens._keep(tally)
    except Exception:  # noqa: BLE001 - counting never gets in the way
        pass


def main(which: str, stdin=None) -> None:
    """Prints the answer for Claude Code, or nothing: then the read goes through."""
    late = threading.Timer(SECONDS, os._exit, (0,))
    late.daemon = True
    try:
        if os.environ.get("CODEGRAPH_AUTO") == "0" or not is_on():
            return
        late.start()
        text = answer(json.loads((stdin or sys.stdin).read()), which)
        late.cancel()
        if text:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                     "permissionDecisionReason": text}}))
    except Exception:  # noqa: BLE001 - a broken hook must not stand between Claude and a file
        pass
    finally:
        late.cancel()


# ---- codegraph offer ----
def command(argv) -> None:
    p = argparse.ArgumentParser(prog="codegraph offer", description="The symbols of a large code file, offered once "
                                "before Claude reads it whole. Without an option: whether it is on.")
    what = p.add_mutually_exclusive_group()
    what.add_argument("--off", action="store_true", help="never stop a read, on this computer")
    what.add_argument("--on", action="store_true", help="offer them again")
    a = p.parse_args(argv)
    try:
        if a.off:
            _switch().parent.mkdir(parents=True, exist_ok=True)
            _switch().touch()
        elif a.on:
            _switch().unlink(missing_ok=True)
    except OSError as err:
        sys.exit(f"cannot change {err.filename}: {err.strerror}")
    print("offering symbols before a large read is " + ("on" if is_on() else "off: `codegraph offer --on`"))
