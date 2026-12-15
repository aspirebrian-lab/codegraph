"""What the plugin's hooks run (hooks/hooks.json): reads the event of Claude Code from stdin
and, when work landed or a session started, starts `codegraph refresh --auto` in the
background for the repositories it is about. Prints nothing and never fails, so a session
never notices it. CODEGRAPH_AUTO=0 turns it off."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from . import repos

_WORD = r"""(?:"[^"]*"|'[^']*'|[^\s;&|]+)"""
_OPTIONS = rf"(?:\s+(?:-[CcR]\s+{_WORD}|-{{1,2}}[\w-]+(?:={_WORD})?))*"
LANDS = re.compile(rf"(?<![\w.-])(?:git(?:\.exe)?{_OPTIONS}\s+(?:commit|push|merge|pull)"
                   rf"|gh(?:\.exe)?{_OPTIONS}\s+pr{_OPTIONS}\s+merge)(?![\w-])")


GOES = re.compile(rf"(?:(?<![\w.-])cd|\s-C)\s+({_WORD})")  # the folders a command works in


def lands(event: dict) -> bool:
    """A shell command that lands work, or a ticket that was set to done."""
    given = event.get("tool_input") or {}
    if str(event.get("tool_name", "")).endswith("save_issue"):
        return str(given.get("state", "")).lower() in ("done", "completed", "merged")
    return bool(LANDS.search(str(given.get("command", ""))))


def main_root(folder):
    """The repository around a folder; for a linked worktree its main repository. Or None."""
    def ask(*args):
        done = subprocess.run(["git", "rev-parse", *args], cwd=folder, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
        return done.stdout.strip() if done.returncode == 0 else ""
    try:
        common = ask("--git-common-dir")
        if not common:
            return None
        common = Path(folder, common).resolve()
        return common.parent if common.name == ".git" else Path(ask("--show-toplevel") or folder)
    except OSError:
        return None


def _folder(cwd: str, word: str) -> str:
    word = os.path.expanduser(word.strip("\"'"))
    if os.name == "nt":  # Git Bash writes C:\\code as /c/code
        word = re.sub(r"^/([A-Za-z])(?=/|$)", r"\1:", word)
    return os.path.join(cwd, word)


def about(event: dict) -> list:
    """The repositories of an event: the one around the session's folder, those the command
    goes to (`cd x`, `git -C x`) or names, and the registered ones below the session's folder
    (a workspace folder)."""
    cwd = event.get("cwd") or os.getcwd()
    command = str((event.get("tool_input") or {}).get("command", ""))
    here = os.path.normcase(os.path.realpath(cwd))
    found = []
    for folder in [cwd, *(_folder(cwd, word) for word in GOES.findall(command))]:
        root = main_root(folder) if os.path.isdir(folder) else None
        if root and not any(repos._same(str(root), f) for f in found):
            found.append(str(root))
    for r in repos.load():
        path = os.path.normcase(os.path.realpath(r["path"]))
        if path.startswith(here.rstrip(os.sep) + os.sep) or r["path"] in command:
            if os.path.isdir(path) and not any(repos._same(path, f) for f in found):
                found.append(r["path"])
    return found


def start(root: str) -> None:
    """A process of its own, that goes on when the session ends. It runs in the plugin's folder:
    `python -m` looks in the current folder first, so in `root` a repository could have its
    own files run by this."""
    package = str(Path(__file__).resolve().parent.parent)
    own = ({"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
           if os.name == "nt" else {"start_new_session": True})
    subprocess.Popen([sys.executable, "-m", "codegraph", "refresh", root, "--auto"], cwd=package,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **own)


def main(stdin=None) -> None:
    if os.environ.get("CODEGRAPH_AUTO") == "0":
        return
    try:
        event = json.loads((stdin or sys.stdin).read())
        if event.get("hook_event_name") == "SessionStart" or lands(event):
            for root in about(event):
                start(root)
    except Exception:  # noqa: BLE001 - a broken hook must not disturb the session
        pass
