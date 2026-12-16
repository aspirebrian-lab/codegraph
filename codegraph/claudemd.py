"""The rules block for a repository's CLAUDE.md, so Claude uses codegraph in the whole ticket flow.

    block(storage, scan, name, key, workflow)   the text, between START and END
    apply(text, new_block)            put it in a CLAUDE.md (add at the end, or replace in place)
    plan(path, new_block)             (unified diff, new text), nothing written

`codegraph claude-md` prints the diff and writes with --write.
"""
from __future__ import annotations

import argparse
import difflib
from pathlib import Path
from typing import Optional

from . import repos

START = "<!-- codegraph:start -->"
END = "<!-- codegraph:end -->"


def block(storage: str, scan: str, name: str, key: Optional[str] = None, workflow: bool = True) -> str:
    """The rules, START..END included, with the commands of this storage and scan mode.
    storage "repo": `.codegraph/` committed in the repo; "local": `~/.codegraph/<name>/`.
    workflow: whether a GitHub workflow keeps `.codegraph/` current after merges (storage repo)."""
    if storage not in ("repo", "local"):
        raise ValueError(f"storage must be repo or local, not {storage!r}")
    if scan not in ("auto", "manual"):
        raise ValueError(f"scan must be auto or manual, not {scan!r}")
    ticket = f"{key.upper()}-123" if key else "ABC-123"
    if storage == "repo":
        status = ".codegraph/STATUS.md"
        update = ("leave `.codegraph/` out of the PR: the GitHub workflow writes it after the merge, and two "
                  "open PRs that both carry it conflict" if workflow else
                  "run `codegraph export --base HEAD` and commit `.codegraph/` into the PR "
                  "(no GitHub workflow updates it, so this is what keeps it current)")
    else:
        status = f"~/.codegraph/{name}/STATUS.md"
        update = f"run `codegraph refresh {name}`"
    lines = [
        START,
        f"## Codegraph ({name})",
        f"1. Taking a ticket, once its goal is clear: get context from codegraph first (`/codegraph:prime {ticket}`, "
        "`codegraph find|node|impact`) when it is not in this conversation or your memory yet, or when it is "
        f"older than the graph's last scan (see `{status}` or `codegraph overview`). "
        "Then read code per symbol, several in one call: `codegraph node <name or path:line> ... --body`. Open a "
        "file only for what the graph does not hold (markup, config, uncommitted code), and then only that part.",
        "2. Before changing code: `codegraph impact <symbol>` on what will change; name what it could affect.",
        f"3. After the change is committed and the PR is made, the status file: {update}.",
        "4. Reviews: `codegraph branch <name>`.",
    ]
    if scan == "manual":
        lines.append("Scan mode manual: nothing scans by itself; `codegraph refresh` (or \"Scan now\" on the start "
                     "page) scans on request.")
    lines.append(END)
    return "\n".join(lines)


def apply(text: str, new_block: str) -> str:
    """Replaces the old block between the markers, or adds the block at the end (blank line
    before). Everything else stays byte for byte; the file's line ends are kept."""
    nl = "\r\n" if "\r\n" in text else "\n"
    new = new_block.replace("\r\n", "\n").strip("\n").replace("\n", nl)
    start = text.find(START)
    end = text.find(END, start + len(START)) if start >= 0 else -1
    if start >= 0 and end >= 0:
        return text[:start] + new + text[end + len(END):]
    if not text.strip():
        return new + nl
    if not text.endswith("\n"):
        text += nl
    if not text.endswith(nl + nl):
        text += nl
    return text + new + nl


def plan(path: Path, new_block: str) -> "tuple[str, str]":
    """(unified diff, new full text) for `path`; the diff is empty when nothing changes."""
    path = Path(path)
    if path.exists():
        with open(path, encoding="utf-8", newline="") as f:
            old = f.read()
    else:
        old = ""
    new = apply(old, new_block)
    diff = "".join(difflib.unified_diff(
        old.splitlines(keepends=True), new.splitlines(keepends=True),
        fromfile=str(path) if path.exists() else "/dev/null", tofile=str(path)))
    return diff, new


def _entry(arg: str) -> "tuple[Path, str, dict]":
    """(repo root, name, raw repos.json entry or {}) for a path or a registered name."""
    from .__main__ import root_of
    root = root_of(arg)
    entry = repos.for_path(str(root)) or {}
    return root, entry.get("name") or root.name, entry


def main(argv) -> None:
    """codegraph claude-md [repo|name] [--storage repo|local] [--scan auto|manual] [--write]"""
    p = argparse.ArgumentParser(prog="codegraph claude-md", description=main.__doc__)
    p.add_argument("repo", nargs="?", default=".")
    p.add_argument("--storage", choices=["repo", "local"])
    p.add_argument("--scan", choices=["auto", "manual"])
    p.add_argument("--write", action="store_true", help="write CLAUDE.md (default: only print the diff)")
    a = p.parse_args(argv)
    root, name, raw = _entry(a.repo)
    from . import storage as stored  # the same defaults as every other command
    storage = a.storage or stored.storage_of(root, raw)
    scan = a.scan or stored.scan_of(raw)
    keys = raw.get("keys") or []
    try:
        new_block = block(storage, scan, name, keys[0] if keys else None,
                          workflow=(root / ".github" / "workflows" / "codegraph.yml").exists())
    except ValueError as err:
        raise SystemExit(str(err))
    target = root / "CLAUDE.md"
    diff, text = plan(target, new_block)
    if not diff:
        print(f"{target}: the codegraph block is already current ({storage}, {scan})")
        return
    print(diff, end="" if diff.endswith("\n") else "\n")
    if a.write:
        with open(target, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        print(f"written: {target}")
    else:
        print("not written: add --write")
