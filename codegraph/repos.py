"""The list of repositories codegraph knows, in ~/.config/codegraph/repos.json.

    {"repos": [{"name": "marteko", "path": "/abs/path", "keys": ["ASP"],
                "projects": ["Marteko language"], "storage": "local", "scan": "manual"}]}

`keys` are ticket prefixes (ASP-12 -> ASP). When two repositories share a prefix, as when
one Linear team holds several projects, `projects` tells them apart.

`storage` ("repo": `.codegraph/` in the repository; "local": only on this computer) and `scan`
("auto" or "manual") are optional; see storage.py for the defaults when they are missing.

The first version of the file was a plain prefix map, {"ASP": "/abs/path"}. It is still
read; the next change writes the new format.
"""
from __future__ import annotations

import json
import os
from pathlib import Path


STORAGE = ("storage", ("repo", "local"))
SCAN = ("scan", ("auto", "manual"))


def config_file() -> Path:
    own = os.environ.get("CODEGRAPH_CONFIG")
    return Path(own) if own else Path.home() / ".config" / "codegraph" / "repos.json"


def load() -> list:
    path = config_file()
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8") or "{}")
    if isinstance(data, dict) and isinstance(data.get("repos"), list):
        return [_clean(r) for r in data["repos"] if r.get("path")]
    # Old format: {"KEY": "/path"}. Several keys may point at one repository.
    found = {}
    for key, where in (data or {}).items():
        if not isinstance(where, str):
            continue
        r = found.setdefault(where, {"name": Path(where).name, "path": where, "keys": [], "projects": []})
        r["keys"].append(key.upper())
    return list(found.values())


def _clean(r: dict) -> dict:
    entry = {"name": r.get("name") or Path(r["path"]).name, "path": r["path"],
             "keys": [k.upper() for k in r.get("keys", [])], "projects": list(r.get("projects", []))}
    for field, allowed in STORAGE, SCAN:
        if r.get(field) in allowed:  # left out when missing: the default depends on the repository
            entry[field] = r[field]
    return entry


def save(repos: list) -> None:
    path = config_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"repos": repos}, indent=2) + "\n", encoding="utf-8")


def _same(a: str, b: str) -> bool:
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def for_path(path: str):
    """The entry of the repository at `path`, or None."""
    return next((r for r in load() if _same(r["path"], str(path))), None)


def add(path: str, name: str = None, keys=(), projects=(), storage: str = None, scan: str = None) -> dict:
    """Adds a repository, or adds keys and projects to the one already there."""
    for (field, allowed), value in ((STORAGE, storage), (SCAN, scan)):
        if value is not None and value not in allowed:
            raise ValueError(f"{field} must be one of: {', '.join(allowed)}")
    repos = load()
    entry = next((r for r in repos if _same(r["path"], path)), None)
    if entry is None:
        name = name or Path(path).name
        if any(r["name"].lower() == name.lower() for r in repos):
            raise ValueError(f"the name `{name}` is taken: pass --name")
        entry = {"name": name, "path": path, "keys": [], "projects": []}
        repos.append(entry)
    elif name:
        entry["name"] = name
    entry["keys"] += [k.upper() for k in keys if k.upper() not in entry["keys"]]
    entry["projects"] += [p for p in projects if p not in entry["projects"]]
    if storage:
        entry["storage"] = storage
    if scan:
        entry["scan"] = scan
    save(repos)
    return entry


def remove(name: str) -> dict:
    repos = load()
    entry = named(name, repos)
    if entry is None:
        raise ValueError(f"no repository named `{name}`")
    repos.remove(entry)
    save(repos)
    return entry


def named(name: str, repos: list = None):
    name = name.lower()
    return next((r for r in (load() if repos is None else repos) if r["name"].lower() == name), None)


def by_key(key: str, project: str = None) -> str:
    """The path of the repository for a ticket prefix, using the project when the prefix
    is shared. Raises ValueError with the choices when it cannot tell."""
    key = key.upper()
    hits = [r for r in load() if key in r["keys"]]
    if project:
        p = project.strip().lower()
        chosen = [r for r in hits if p in (x.lower() for x in r["projects"])]
        if len(chosen) == 1:
            return chosen[0]["path"]
        # A repository without projects takes the prefix for every project not named elsewhere.
        if not chosen:
            loose = [r for r in hits if not r["projects"]]
            if len(loose) == 1:
                return loose[0]["path"]
    elif len(hits) > 1:
        loose = [r for r in hits if not r["projects"]]
        if len(loose) == 1:
            return loose[0]["path"]
    if len(hits) == 1:
        return hits[0]["path"]
    if not hits:
        raise ValueError(f"no repository has the key {key}: `codegraph add <path> --key {key}`")
    names = ", ".join(f"{r['name']} ({', '.join(r['projects']) or 'no project'})" for r in hits)
    raise ValueError(f"{key} is used by {names}: pass --project or --repo")
