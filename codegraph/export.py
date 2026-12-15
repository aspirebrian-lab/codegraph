"""The graph of the base as small text files that a repository keeps in git: `.codegraph/`.

    .codegraph/meta.json          format, base commit, languages, codegraph version
    .codegraph/graph/<group>.txt  one file per crate, package or folder

A group file lists its source files, sorted; under each file one line per symbol, sorted,
with tab-separated fields:

    key  kind  first-last  name  id  in  calls  uses  doc

`key` is a short hash of the symbol's id, the same on every run, so adding a symbol does
not change other lines. `in` holds the keys of what it sits in (empty: only its own file,
`-`: nothing). `calls` and `uses` are space-separated keys; a key ending in `?` was linked by
name only. A file line starts with `@`: path, language, key, calls, uses.

No bodies, no absolute paths, nothing about the machine: only names, kinds and line
numbers from code that is already in the repository.
"""
from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from pathlib import Path

from .graph import Graph, Node

FORMAT = 1
FOLDER = ".codegraph"
DIGITS = "0123456789abcdefghijklmnopqrstuvwxyz"


def _hash(text: str, size: int) -> str:
    n = int(hashlib.sha1(text.encode("utf-8")).hexdigest(), 16)
    out = ""
    for _ in range(size):
        n, r = divmod(n, 36)
        out += DIGITS[r]
    return out


def keys_for(ids) -> dict:
    """id -> short key, 6 characters, longer only where two ids would share one."""
    keys, size, todo = {}, 6, sorted(ids)
    while todo:
        seen = defaultdict(list)
        for i in todo:
            seen[_hash(i, size)].append(i)
        todo = []
        for k, owners in seen.items():
            if len(owners) == 1 and k not in keys.values():
                keys[owners[0]] = k
            else:
                todo += owners
        size += 1
    return keys


def _short_id(n: Node) -> str:
    """Ids repeat the file or group they are in; write that part as `.` or empty."""
    prefix = n.id.split(":", 1)[0]
    for tag, part in ((".", n.file), ("", n.group)):
        if part and n.id.startswith(f"{prefix}:{part}:"):
            return f"{prefix}:{tag}:" + n.id[len(prefix) + len(part) + 2:]
    return n.id


def _long_id(short: str, file: str, group: str) -> str:
    prefix, _, rest = short.partition(":")
    if rest.startswith(".:"):
        return f"{prefix}:{file}:{rest[2:]}"
    if rest.startswith(":"):
        return f"{prefix}:{group}:{rest[1:]}"
    return short


def _clean(text: str) -> str:
    return text.replace("\t", " ").replace("\r", " ").replace("\n", " ").strip()


def group_file(group: str) -> str:
    name = "".join(c if c.isalnum() or c in "-_." else "_" for c in group.replace("/", "__"))
    return (name.strip(".") or "_root") + ".txt"


def write(graph: Graph, repo: Path) -> dict:
    """Writes `.codegraph/` into the repository; returns what it wrote."""
    keys = keys_for(graph.nodes)
    parent, calls, uses = defaultdict(list), defaultdict(list), defaultdict(list)
    for src, dst, kind, how in graph.edges:
        if kind == "contains":
            parent[dst].append(src)
        else:
            ref = keys[dst] + ("" if how == "exact" else "?")
            (calls if kind == "calls" else uses)[src].append(ref)

    groups = defaultdict(lambda: defaultdict(list))
    files = {}
    for n in graph.nodes.values():
        if n.kind == "file":
            files[n.file] = n
            groups[n.group].setdefault(n.file, [])
            continue
        holders = parent.get(n.id, [])
        inside = ("" if holders == ["file:" + n.file]
                  else " ".join(sorted(keys[h] for h in holders)) if holders else "-")
        groups[n.group][n.file].append("\t".join([
            keys[n.id], n.kind, f"{n.line}-{n.end}", _clean(n.name), _short_id(n), inside,
            " ".join(sorted(calls[n.id])), " ".join(sorted(uses[n.id])), _clean(n.doc)]).rstrip("\t"))

    folder = repo / FOLDER / "graph"
    folder.mkdir(parents=True, exist_ok=True)
    written = set()
    for group, by_file in groups.items():
        lines = [f"codegraph graph {FORMAT}", f"group {group}"]
        for path in sorted(by_file):
            f = files.get(path)
            if f is not None:
                fid = f.id
                lines += ["", "\t".join(["@" + path, f.lang, keys[fid], " ".join(sorted(calls[fid])),
                                         " ".join(sorted(uses[fid]))]).rstrip("\t")]
            else:  # symbols without a file node: keep their language
                some = next(n for n in graph.nodes.values() if n.file == path)
                lines += ["", "\t".join(["@" + path, some.lang])]
            lines += [" " + line for line in sorted(by_file[path])]
        name = group_file(group)
        written.add(name)
        _write_if_changed(folder / name, "\n".join(lines) + "\n")
    for old in folder.glob("*.txt"):
        if old.name not in written:
            old.unlink()

    from . import __version__
    meta = {"format": FORMAT, "commit": graph.commit, "base": graph.base,
            "languages": sorted({n.lang for n in graph.nodes.values() if n.lang}),
            "codegraph": __version__}
    _write_if_changed(repo / FOLDER / "meta.json", json.dumps(meta, indent=2) + "\n")
    size = sum(p.stat().st_size for p in (repo / FOLDER).rglob("*") if p.is_file())
    return {"files": len(written) + 1, "bytes": size, "nodes": len(graph.nodes)}


def _write_if_changed(path: Path, text: str) -> None:
    data = text.encode("utf-8")  # bytes: the same "\n" line ends on Windows (Python 3.9 has no newline=)
    if not path.exists() or path.read_bytes() != data:
        path.write_bytes(data)


def read(repo: Path):
    """(graph, meta) from `.codegraph/`, or (None, None) when there is none or it is too new."""
    meta_file = repo / FOLDER / "meta.json"
    if not meta_file.exists():
        return None, None
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    if meta.get("format") != FORMAT:
        return None, meta
    g = Graph("", meta.get("base", ""), meta.get("commit", ""))
    by_key, pending = {}, []
    for gf in sorted((repo / FOLDER / "graph").glob("*.txt")):
        group, path, lang, fid = "", "", "", None
        for raw in gf.read_bytes().decode("utf-8").replace("\r\n", "\n").split("\n"):
            if raw.startswith("group "):
                group = raw[6:]
            elif raw.startswith("@"):
                f = raw[1:].split("\t")
                path, lang = f[0], f[1] if len(f) > 1 else ""
                if len(f) >= 3:
                    fid = g.file_node(path, lang, group)
                    by_key[f[2]] = fid
                    pending.append((fid, f[3] if len(f) > 3 else "", f[4] if len(f) > 4 else ""))
                else:
                    fid = None
            elif raw.startswith(" ") and path:
                f = raw[1:].split("\t") + [""] * 9
                key, kind, span, name, short, inside, c, u, doc = f[:9]
                first, _, last = span.partition("-")
                nid = _long_id(short, path, group)
                g.add(Node(nid, name, kind, lang, path, int(first or 0),
                           int(last or 0), doc, group))
                by_key[key] = nid
                pending.append((nid, c, u, inside, fid))
    for item in pending:
        nid, c, u = item[0], item[1], item[2]
        if len(item) == 5:
            inside, fid = item[3], item[4]
            holders = [fid] if inside == "" else [] if inside == "-" else [by_key.get(k) for k in inside.split()]
            for holder in holders:
                if holder:
                    g.link(holder, nid, "contains")
        for kind, refs in (("calls", c), ("uses", u)):
            for ref in refs.split():
                name_only = ref.endswith("?")
                dst = by_key.get(ref.rstrip("?"))
                if dst:
                    g.link(nid, dst, kind, "name" if name_only else "exact")
    return g, meta
