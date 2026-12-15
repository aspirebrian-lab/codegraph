"""The graph of the base as small text files that a repository keeps in git: `.codegraph/`.

    .codegraph/meta.json          format, base commit, languages, codegraph version
    .codegraph/graph/<group>.txt  one file per crate, package or folder
    .codegraph/STATUS.md          what was scanned and when (see storage.py); not graph data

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

from .graph import READS, Graph, Node

FORMAT = 1
# Merges never stop on these files: both sides' lines are kept (a reader takes the first of a
# symbol), and the next export after the merge writes them clean. GitHub folds them in reviews.
ATTRIBUTES = "* merge=union linguist-generated=true\n"
FOLDER = ".codegraph"
STATUS = "STATUS.md"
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
    return write_to(graph, repo / FOLDER)


def write_to(graph: Graph, root: Path) -> dict:
    """Writes the graph files into any folder (`.codegraph/`, or a local storage folder)."""
    files = render(graph)
    folder = root / "graph"
    folder.mkdir(parents=True, exist_ok=True)
    for rel, text in files.items():
        _write_if_changed(root / rel, text)
    for old in folder.glob("*.txt"):
        if "graph/" + old.name not in files:
            old.unlink()
    size = sum(p.stat().st_size for p in root.rglob("*") if p.is_file())
    return {"files": len(files), "bytes": size, "nodes": len(graph.nodes)}


def check(graph: Graph, repo: Path) -> list:
    """What differs between `.codegraph/` and the graph: a list of lines, empty when current.
    Names the source files whose symbols or links differ."""
    return check_in(graph, repo / FOLDER)


def check_in(graph: Graph, root: Path) -> list:
    """`check` for any folder. STATUS.md is not graph data and never makes it stale."""
    want, problems = render(graph), []
    have = {}
    if root.exists():
        have = {p.relative_to(root).as_posix(): p.read_bytes().decode("utf-8").replace("\r\n", "\n")
                for p in root.rglob("*") if p.is_file() and p.name != STATUS}
    if not have:
        return [f"no {root.name}/ yet: run `codegraph export`"]
    try:
        old_meta = json.loads(have.get("meta.json", "{}") or "{}")
    except ValueError:
        old_meta = {}
    new_meta = json.loads(want["meta.json"])
    for field in ("format", "commit", "languages", "reads"):
        if old_meta.get(field) != new_meta.get(field):
            problems.append(f"meta.json: {field} {old_meta.get(field)!r} should be {new_meta.get(field)!r}")
    for rel in sorted(set(want) | set(have)):
        if rel == "meta.json" or want.get(rel) == have.get(rel):
            continue
        a, b = _blocks(have.get(rel, "")), _blocks(want.get(rel, ""))
        for path in sorted(set(a) | set(b)):
            if a.get(path) != b.get(path):
                what = "missing" if path not in a else "gone" if path not in b else "changed"
                problems.append(f"{path}: {what}")
        if a == b:
            problems.append(f"{rel}: header differs")
    return problems


def _blocks(text: str) -> dict:
    """source path -> its lines in a group file."""
    blocks, path = {}, None
    for line in text.split("\n"):
        if line.startswith("@"):
            path = line[1:].split("\t", 1)[0]
            blocks[path] = [line]
        elif path is not None and line:
            blocks[path].append(line)
    return blocks


def render(graph: Graph) -> dict:
    """The files of `.codegraph/`, relative path -> text."""
    out = {}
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
        out["graph/" + group_file(group)] = "\n".join(lines) + "\n"

    from . import __version__
    meta = {"format": FORMAT, "commit": graph.commit,
            "languages": sorted({n.lang for n in graph.nodes.values() if n.lang}),
            "reads": READS, "codegraph": __version__}
    out["meta.json"] = json.dumps(meta, indent=2) + "\n"
    out[".gitattributes"] = ATTRIBUTES
    return out


def _write_if_changed(path: Path, text: str) -> None:
    data = text.encode("utf-8")  # bytes: the same "\n" line ends on Windows (Python 3.9 has no newline=)
    if not path.exists() or path.read_bytes() != data:
        path.write_bytes(data)


def read(repo: Path):
    """(graph, meta) from `.codegraph/`, or (None, None) when there is none or it is too new."""
    return read_from(repo / FOLDER)


def read_from(root: Path):
    """`read` for any folder."""
    meta_file = root / "meta.json"
    if not meta_file.exists():
        return None, None
    try:
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
    except ValueError:  # e.g. both sides of a merge kept: index again
        return None, None
    if meta.get("format") != FORMAT:
        return None, meta
    g = Graph("", meta.get("base", ""), meta.get("commit", ""))
    by_key, pending = {}, []
    for gf in sorted((root / "graph").glob("*.txt")):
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
