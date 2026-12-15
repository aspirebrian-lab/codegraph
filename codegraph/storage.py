"""Where a repository's graph is kept, and what the scan left there.

Per repository (in repos.json) two settings:

    storage  "repo"   `.codegraph/` inside the repository, committed so others can use it
             "local"  only on this computer, in ~/.codegraph/<name>/ (CODEGRAPH_HOME changes that)
    scan     "auto" or "manual": who starts a scan (this module only keeps the setting)

When `storage` is missing it is "repo" if the repository has `.codegraph/meta.json`, else
"local". `scan` defaults to "manual". Either folder holds the same files (see export.py) and a
STATUS.md that tells people and Claude what the last scan found. "local" never writes into
the repository.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

from . import export, repos

STORAGES = ("repo", "local")
SCANS = ("auto", "manual")


def home() -> Path:
    """The folder with the local graphs: CODEGRAPH_HOME, else ~/.codegraph."""
    own = os.environ.get("CODEGRAPH_HOME")
    return Path(own) if own else Path.home() / ".codegraph"


def storage_of(repo_root: Path, entry=None) -> str:
    """"repo" or "local": the entry's setting, else by whether the repository has `.codegraph/`."""
    if entry and entry.get("storage") in STORAGES:
        return entry["storage"]
    return "repo" if (Path(repo_root) / export.FOLDER / "meta.json").exists() else "local"


def scan_of(entry=None) -> str:
    return entry["scan"] if entry and entry.get("scan") in SCANS else "manual"


def name_of(repo_root: Path, entry=None) -> str:
    return (entry or {}).get("name") or Path(repo_root).name


def _folder(repo_root: Path, entry, storage: str) -> Path:
    if storage == "repo":
        return Path(repo_root) / export.FOLDER
    return home() / name_of(repo_root, entry)


def status_dir(repo_root: Path, entry=None) -> Path:
    """The folder that holds the graph: <repo>/.codegraph, or ~/.codegraph/<name>."""
    return _folder(repo_root, entry, storage_of(repo_root, entry))


def read(repo_root: Path, entry=None):
    """(graph, meta) from wherever the storage says, or (None, None)."""
    return export.read_from(status_dir(repo_root, entry))


def write(graph, repo_root: Path, entry, summary: dict) -> dict:
    """Writes the graph files and STATUS.md to the storage folder; returns what it wrote
    (`files`, `bytes`, `nodes`, `folder`). With storage "local" nothing goes into the repository."""
    folder = status_dir(repo_root, entry)
    done = export.write_to(graph, folder)
    write_status(folder, status_md(summary, dict(entry or {}, storage=storage_of(repo_root, entry))))
    done["folder"] = str(folder)
    return done


def write_status(folder: Path, text: str) -> None:
    """Writes STATUS.md as bytes with "\\n" line ends. A scan that changes nothing except the
    time keeps the old file, so a committed STATUS.md gives no diff."""
    path = Path(folder) / export.STATUS
    data = text.encode("utf-8")
    if path.exists():
        old = path.read_bytes().decode("utf-8", "replace").replace("\r\n", "\n")
        if _without_time(old) == _without_time(text):
            return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _without_time(text: str) -> str:
    return "\n".join(l for l in text.split("\n") if not l.startswith("Scanned: "))


def status_md(summary: dict, entry=None) -> str:
    """STATUS.md: short markdown for people and for Claude. Same input, same text; only the
    `Scanned:` line is the time of the scan (summary["built"])."""
    entry = entry or {}
    name = entry.get("name") or summary.get("repo", "")
    storage = entry.get("storage") if entry.get("storage") in STORAGES else "local"
    where = ("`.codegraph/` in the repository, committed" if storage == "repo"
             else "only on this computer (not in the repository)")
    langs = ", ".join(summary.get("languages") or []) or "none found"
    incoming = summary.get("branches") or []
    lines = [f"# codegraph status: {name}", "",
             f"- Repository: {name}",
             f"- Base: {summary.get('base', '')} @ {str(summary.get('commit', ''))[:7]} (commit of the last scan)",
             f"- Languages: {langs}",
             f"- Graph: {summary.get('nodes', 0)} nodes, {summary.get('connections', 0)} connections",
             f"- Incoming branches: {len(incoming)}"]
    for b in incoming:
        lines.append(f"  - {b['name']}: {b['changed']} changed, {b['affected']} affected")
    notes = summary.get("notes") or []
    lines.append("- Notes:" + (" none" if not notes else ""))
    lines += [f"  - {n}" for n in notes]
    lines += [f"- Storage: {storage} ({where})",
              f"- Scan: {scan_of(entry)}",
              f"Scanned: {summary.get('built', '')}", ""]
    return "\n".join(lines)


def move(repo_root: Path, entry, to: str) -> list:
    """Switches the storage to "repo" or "local" and moves the files. Returns lines telling
    what to commit or delete. The setting is saved in repos.json (the repository is
    registered if it was not)."""
    if to not in STORAGES:
        raise ValueError(f"storage must be one of: {', '.join(STORAGES)}")
    repo_root = Path(repo_root)
    known = repos.for_path(str(repo_root))
    saved = repos.add(str(repo_root), name=None if known else (entry or {}).get("name"), storage=to)
    if entry is not None:
        entry.update(saved)
    entry = saved
    src_kind = "local" if to == "repo" else "repo"
    src, dst = _folder(repo_root, entry, src_kind), _folder(repo_root, entry, to)
    if not (src / "meta.json").exists():
        command = "export" if to == "repo" else "refresh " + entry["name"]
        return [f"storage is now {to}; nothing to move: run `codegraph {command}`"]
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst)
    if to == "repo":
        shutil.rmtree(src)  # ours to remove: nothing of it is in git
        return [f"storage is now repo: {dst}",
                f"commit it: git add {export.FOLDER} && git commit -m 'Add {export.FOLDER}'"]
    # The repository's own copy is tracked by git: it is for the user to remove.
    return [f"storage is now local: {dst}",
            f"delete it from the repository and commit: git rm -r {export.FOLDER} && git commit -m 'Remove {export.FOLDER}'",
            "if the GitHub workflow keeps it current, remove .github/workflows/codegraph.yml too"]
