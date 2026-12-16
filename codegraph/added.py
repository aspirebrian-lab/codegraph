"""What a branch adds: declarations that the base does not have.

The graph describes the base, so a function that only exists on a branch is no node in it. For
every file a branch changes, the declarations of both sides (`base...branch`) are read and
compared: a name the old side lacks is new. The branch carries those as nodes of its own, with
links by name to the base and to each other; the base graph stays as it is.

Python, JavaScript, TypeScript and Marteko are read by their adapters' own rules. The Rust and C#
adapters need a tool that indexes a whole checkout, too slow for every branch: here their source
is read instead, giving the names that the tool gives.
"""
from __future__ import annotations

import ast
import re
import subprocess
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import PurePosixPath

from . import files as files_mod, indexers, javascript, marteko, python
from .graph import Graph, Node

LANGS = {".py": "python", ".mko": "marteko", ".rs": "rust", ".cs": "csharp", **javascript.SUFFIXES}
SKIP_DIRS = {"python": python.SKIP_DIRS, "marteko": marteko.SKIP_DIRS}
NOT_LINKED = {"file", "module", "field", "test", "answer"}  # no name that code uses
BLANK = re.compile(r"[^\n]")


@dataclass
class Decl:
    name: str    # as the adapter names it: `Cart.add()`
    kind: str
    line: int    # 1-based
    end: int
    doc: str = ""


@dataclass
class Source:
    lang: str
    code: str    # comments and strings blanked, lines kept
    decls: list  # in order of line
    imports: dict = None  # Python: {local name: imported name}; None: the language does not say


def plain(name: str) -> str:
    """`Cart.add()` -> `Cart.add`; rust-analyzer's "`View<'a>`.compare()" -> `View.compare`."""
    return re.sub(r"`([^`<]*)[^`]*`", r"\1", name).rstrip("()")


def short(name: str) -> str:
    return plain(name).rsplit(".", 1)[-1]


# ---- the declarations of one file ------------------------------------------------------------

def language(path: str):
    """The language of a path when its declarations can be read, else None."""
    p = PurePosixPath(path)
    lang = LANGS.get(p.suffix.lower())
    if not lang or path.endswith((".min.js", ".d.ts")):
        return None
    return None if set(p.parts[:-1]) & (files_mod.SKIP_DIRS | SKIP_DIRS.get(lang, set())) else lang


def read(path: str, text: str):
    """The Source of a file, or None when its code cannot be read."""
    lang = language(path)
    if not lang or len(text) > files_mod.MAX_BYTES:
        return None
    text = text.replace("\r\n", "\n")
    if lang == "python":
        return _python(path, text)
    if lang == "marteko":
        decls = [Decl(label, marteko.KIND[key], first + 1, last + 1)
                 for key, _, label, first, last in marteko.labelled(text)]
        return Source(lang, _blank(MARTEKO_TEXT, text), decls)
    if lang == "rust":
        code = _blank_rust(text)
        return Source(lang, code, _rust(code))
    if lang == "csharp":
        code = indexers.blank_csharp(text)
        return Source(lang, code, _csharp(code))
    if javascript.bundled(text):
        return None
    if path.lower().endswith((".html", ".htm")):
        text = javascript.script_only(text)
    code = javascript.scan(text)[0]
    return Source(lang, code, [Decl(d["qual"] + ("" if d["kind"] == "class" else "()"), d["kind"], d["line"], d["last"])
                               for d in javascript.nested(code)])


def _blank(pattern, text: str) -> str:
    return pattern.sub(lambda m: BLANK.sub(" ", m.group()), text)


MARTEKO_TEXT = re.compile(r'//[^\n]*|"(?:\\.|[^"\\\n])*"')
PYTHON_TEXT = re.compile(r"""#[^\n]*|'{3}(?:\\.|[^\\])*?'{3}|"{3}(?:\\.|[^\\])*?"{3}"""
                         r"""|'(?:\\.|[^'\\\n])*'|"(?:\\.|[^"\\\n])*\"""", re.S)
# A lifetime (`'a`) is no character: that one closes right after one character or escape.
RUST_TEXT = re.compile(r"""//[^\n]*|/\*|\bb?r(\#*)".*?"\1|"(?:\\.|[^"\\])*"|'(?:\\[^\n]{1,10}?|[^'\\\n])'""", re.S)


def _blank_rust(text: str) -> str:
    out, i = [], 0
    while True:
        m = RUST_TEXT.search(text, i)
        if not m:
            return "".join(out) + text[i:]
        end = m.end()
        if m.group() == "/*":  # a comment can hold comments
            depth = 1
            while depth:
                mark = re.compile(r"/\*|\*/").search(text, end)
                depth += 0 if not mark else 1 if mark.group() == "/*" else -1
                end = mark.end() if mark else len(text)
                if not mark:
                    break
        out += [text[i:m.start()], BLANK.sub(" ", text[m.start():end])]
        i = end


def _python(path: str, text: str):
    try:
        tree = ast.parse(text, filename=path)
        graph = Graph()
        module = python._Module(path, tree, "file:" + path)
        python._define(graph, module, tree.body, module.fid, "", None, "")
    except (SyntaxError, ValueError, RecursionError):
        return None
    imports = {}
    for stmt in ast.walk(tree):
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            for a in stmt.names:
                imports[a.asname or a.name.split(".")[0]] = a.name.rsplit(".", 1)[-1]
    decls = [Decl(n.name, n.kind, n.line, n.end, n.doc) for n in graph.nodes.values()]
    return Source("python", _blank(PYTHON_TEXT, text), sorted(decls, key=lambda d: (d.line, -d.end)), imports)


RUST = re.compile(
    r"(?:^|(?<=[{};]))[ \t]*(?:\#\[[^\n]*?\][ \t]*)*(?:pub\b(?:\s*\([^)]*\))?\s*)?(?:(?:default|async|const|unsafe|extern)\s+)*"
    r"(?:(?P<key>fn|struct|enum|union|trait|type|const|static|macro_rules!)\s+(?:mut\s+)?(?:r\#)?(?P<name>[A-Za-z_]\w*)|(?P<impl>impl)\b)", re.M)
RUST_KIND = {"fn": "function", "const": "const", "static": "const", "macro_rules!": "macro"}


def _close(code: str, i: int, pairs: dict, stop: str = ";"):
    """(end, opening brace or None) of a declaration from `i`: the `}` of its body, or `;`."""
    while i < len(code):
        if code[i] == "{":
            return pairs.get(i, len(code)), i
        if code[i] in stop:
            return i + 1, None
        i = pairs.get(i, len(code)) if code[i] in "([" else i + 1
    return len(code), None


def _generics(text: str) -> str:
    """`text` without what stands between `<` and `>`; the `>` of `->` is none."""
    out, depth = [], 0
    for i, c in enumerate(text):
        if c == "<":
            depth += 1
        elif c == ">" and text[i - 1:i] != "-":
            depth -= 1
        elif depth <= 0:
            out.append(c)
    return "".join(out)


def _rust(code: str) -> list:
    pairs, found, around = javascript._pairs(code), [], []  # around: (end, type) of impl and trait
    for m in RUST.finditer(code):
        start = m.end() - len(m.group().lstrip())
        while around and around[-1][0] <= start:
            around.pop()
        key, name = m.group("key"), m.group("name")
        if not key:
            end, brace = _close(code, m.end(), pairs)
            if brace:
                head = re.split(r"\bwhere\b", _generics(code[m.end():brace]))[0]
                owner = re.findall(r"\w+", re.split(r"\bfor\b", head)[-1])
                around.append((end, owner[-1] if owner else ""))
            continue
        end = _close(code, m.end(), pairs)[0]
        if key in ("const", "static"):  # a brace in the value does not end it
            end = javascript._statement_end(code, m.end(), pairs)
            while end < len(code) and code[end] != ";":
                end = javascript._statement_end(code, end + 1, pairs)
        if name != "_":
            owner = around[-1][1] + "." if around and around[-1][1] else ""
            found.append((owner + name + ("()" if key == "fn" else ""), RUST_KIND.get(key, "type"), start, end))
        # What stands inside a function has no type around it.
        around.append((end, name if key == "trait" else ""))
    return _lines(code, found)


CS_WORDS = r"(?:public|private|protected|internal|static|sealed|abstract|partial|readonly|ref|unsafe|new|virtual|override|async|extern|required|file|volatile)"
CS_TYPE = re.compile(rf"(?:^|(?<=[{{}};\]]))\s*(?:{CS_WORDS}\s+)*(?P<key>class|interface|struct|record(?:\s+(?:class|struct))?|enum)\s+(?P<name>[A-Za-z_]\w*)", re.M)
CS_METHOD = re.compile(rf"\s*(?P<words>(?:{CS_WORDS}\s+)*)(?P<type>[\w.]+(?:\s*<[^;={{}}()]*>)?(?:\[[,\s]*\]|\?)*\s+|\([^;{{}}()]*\)\??\s+)?(?:[\w.]+\.)?(?P<name>[A-Za-z_]\w*)\s*(?:<[^;={{}}()]*>)?\s*\(")


def _csharp(code: str) -> list:
    pairs, found, types = javascript._pairs(code), [], []
    for m in CS_TYPE.finditer(code):
        start = m.end() - len(m.group().lstrip())
        end, brace = _close(code, m.end(), pairs)
        types.append((start, end, brace, m.group("key").split()[0], m.group("name")))
    quals = {}
    for start, end, brace, key, name in types:
        outer = [t for t in types if t[0] < start and end <= t[1]]
        quals[start] = (quals[outer[-1][0]] + "." if outer else "") + name
        found.append((quals[start], "class" if key == "class" else "type", start, end))
        i = brace + 1 if brace and key != "enum" else end
        while i < end - 1:  # its members, one after the other
            at = javascript.SPACE.match(code, i).end()
            if code[at:at + 1] == "[":  # an attribute
                i = pairs.get(at, end)
                continue
            m = CS_METHOD.match(code, at)
            stop = indexers.csharp_end(code, at, ".", pairs)
            if m and m.end() <= stop and (m.group("type") or m.group("name") == name) and not CS_TYPE.match(code, at):
                stop = indexers.csharp_end(code, m.end() - 1, "()", pairs)
                found.append((f"{quals[start]}.{m.group('name')}()", "function", at, stop))
            i = max(stop, at + 1)
    return _lines(code, sorted(found, key=lambda f: (f[2], -f[3])))


def _lines(code: str, found: list) -> list:
    starts = [0] + [m.end() for m in re.finditer("\n", code)]
    return [Decl(name, kind, bisect_right(starts, a), bisect_right(starts, max(a, b - 1))) for name, kind, a, b in found]


def new_in(old, new: Source) -> list:
    """The declarations of `new` whose name `old` (None: a new file) does not have. With more of
    one name (overloads) than before, the ones whose first line is not in the old file."""
    if old is None:
        return list(new.decls)
    before, lines = Counter(d.name for d in old.decls), new.code.split("\n")
    known = {line.strip() for line in old.code.split("\n")}
    same = defaultdict(list)
    for d in new.decls:
        same[d.name].append(d)
    out = []
    for name, decls in same.items():
        extra = len(decls) - before[name]
        if extra > 0:
            out += sorted(decls, key=lambda d: lines[d.line - 1].strip() in known)[:extra]
    return sorted(out, key=lambda d: (d.line, -d.end))


# ---- names -----------------------------------------------------------------------------------

def family(lang: str) -> str:
    return "javascript" if lang == "typescript" else lang


class Names:
    """The declarations of the base graph by name, to link what a branch adds to them."""

    def __init__(self, graph: Graph):
        self.graph = graph
        self.by_name, self.in_file, self.folders = defaultdict(list), defaultdict(list), {}
        for n in graph.nodes.values():
            if n.kind == "file":
                folder = n.file.rpartition("/")[0]
                self.folders.setdefault((folder, family(n.lang)), n.group)
            elif n.kind != "module":
                self.in_file[n.file].append(n)
                if n.kind not in NOT_LINKED:
                    self.by_name[family(n.lang), short(n.name)].append(n)

    def group(self, path: str, lang: str) -> str:
        """The group of a file: its own, else that of its neighbours, else its top folder."""
        node = self.graph.nodes.get("file:" + path)
        if node:
            return node.group
        folder = path.rpartition("/")[0]
        while folder and (folder, family(lang)) not in self.folders:
            folder = folder.rpartition("/")[0]
        return self.folders.get((folder, family(lang)), files_mod.group_of(path))

    def at(self, path: str, decl: Decl):
        """The base node of a declaration that was there already, or None."""
        same = [n for n in self.in_file.get(path, ()) if plain(n.name) == plain(decl.name)]
        same = same or [n for n in self.in_file.get(path, ()) if short(n.name) == short(decl.name)]
        return same[0] if len(same) == 1 else None


WORD = re.compile(r"(?<![\w$])[A-Za-z_$][\w$]*")
# An import is no use of a name. (In Marteko `use Card` is one: it has no imports.)
IMPORT = {"python": ("import ", "from "), "javascript": ("import ",), "rust": ("use ", "pub use "), "csharp": ("using ",)}
CALLED = re.compile(r"\s*(?:::\s*)?(?:<[^<>(){};\n]*>)?\s*\(|!\s*[(\[{]")
OWN = re.compile(r"(?<![\w$])(?:self|this|cls)\.$")
BEFORE = re.compile(r"(?:([\w$]+)|[)\]}>?])?\s*(\?\.|\.|::|->)\s*$")


@dataclass
class File:
    """A file that the branch changes: its path in the base and on the branch, and its code."""
    old: str
    path: str
    source: Source
    owners: list = field(default_factory=list)  # [(Decl, node id or None)], in order of line


def _targets(word: str, before, inside: str, f: File, names: Names, fresh: dict, group: str) -> list:
    """The nodes that `word` can mean: one when it is clear."""
    lang = family(f.source.lang)
    imports = f.source.imports
    if imports is not None and not before:
        word = imports.get(word, word)
    found = names.by_name.get((lang, word), []) + fresh.get((lang, word), [])
    if not found:
        return []
    here = [n for n in found if n.file in (f.old, f.path)]
    if before:
        left, mark = before.group(1) or "", before.group(2)
        if left in ("self", "this", "cls", "Self"):
            return [n for n in here if plain(n.name) == f"{inside}.{word}"]
        if left[:1].isupper():
            return [n for n in found if plain(n.name) == f"{left}.{word}"]
        stem = (imports or {}).get(left, left)
        files = [n for n in found if "." not in n.name and
                 stem in (PurePosixPath(n.file).stem, PurePosixPath(n.file).parent.name)]
        if files or mark == "::":
            return files
        if lang == "javascript" or word in python.COMMON or left in (imports or {}):
            return []
        return [n for n in found if "." in n.name]  # a method: only when one type has it
    if inside:
        member = [n for n in here if plain(n.name) == f"{inside}.{word}"]
        if member and lang in ("csharp", "javascript", "marteko"):
            return member
    if here:
        return [n for n in here if "." not in n.name] or (here if lang != "rust" else [])
    if imports is not None and word not in imports.values():
        return []  # Python says what comes from elsewhere
    found = [n for n in found if "." not in n.name]
    return [n for n in found if n.group == group] or found


def links(f: File, names: Names, fresh: dict, group: str, file_id, every: bool = False):
    """(source id, target id, kind) for each name in the file that means one node, where the
    source or the target is new. With `every`, links between what was there already count too,
    and so does a method that is only passed on (`{"a": self.a}`)."""
    out = set()
    code, starts = f.source.code, [0] + [m.end() for m in re.finditer("\n", f.source.code)]
    new = {n.id for found in fresh.values() for n in found} | ({file_id} if file_id not in names.graph.nodes else set())
    declared = Counter((d.line, short(d.name)) for d, _ in f.owners)
    skip = IMPORT.get(family(f.source.lang), ())
    for m in WORD.finditer(code):
        word = m.group()
        called = bool(CALLED.match(code, m.end())) or (every and bool(OWN.search(code, max(0, m.start() - 8), m.start())))
        if not called and not word[0].isupper():
            continue
        line = bisect_right(starts, m.start())
        if declared[line, word] > 0:  # its first place on the line is the declaration itself
            declared[line, word] -= 1
            continue
        if code[starts[line - 1]:m.start()].lstrip().startswith(skip):
            continue
        around = [o for o in f.owners if o[0].line <= line <= o[0].end]
        owner = min(reversed(around), key=lambda o: o[0].end - o[0].line) if around else None
        src = owner[1] if owner else file_id
        if not src:
            continue
        inside = plain(owner[0].name).rpartition(".")[0] if owner else ""
        before = BEFORE.search(code, max(starts[line - 1], m.start() - 80), m.start())
        hit = _targets(word, before, inside, f, names, fresh, group)
        if len(hit) != 1 or hit[0].id == src or not (every or src in new or hit[0].id in new):
            continue
        if not called and hit[0].kind == "function":
            continue
        out.add((src, hit[0].id, "calls" if hit[0].kind == "function" else "uses"))
    return out


# ---- a branch --------------------------------------------------------------------------------

def _changed_files(repo: str, base: str, ref: str) -> list:
    """[(path in the base or None, path on the branch)] of the files a branch adds or changes."""
    out = subprocess.run(["git", "diff", "--name-status", "-z", "--find-renames", f"{base}...{ref}"], cwd=repo,
                         check=True, capture_output=True).stdout.decode("utf-8", "replace").split("\0")
    found, i = [], 0
    while i < len(out) - 1:
        status, two = out[i][:1], out[i][:1] in ("R", "C")
        old, new = out[i + 1], out[i + 2] if two else out[i + 1]
        i += 3 if two else 2
        if status != "D" and language(new) and "\n" not in old + new:
            found.append((None if status in ("A", "C") else old, new))
    return found


def _contents(repo: str, specs: list) -> list:
    """The text of each `commit:path` in one git process; None for what is not a file."""
    if not specs:
        return []
    raw = subprocess.run(["git", "cat-file", "--batch"], cwd=repo, check=True, capture_output=True,
                         input="".join(s + "\n" for s in specs).encode()).stdout
    out, i = [], 0
    for _ in specs:
        end = raw.index(b"\n", i)
        head, i = raw[i:end].rsplit(b" ", 2), end + 1
        if len(head) != 3 or not head[2].isdigit():  # `<spec> missing`
            out.append(None)
            continue
        size = int(head[2])
        out.append(raw[i:i + size].decode("utf-8-sig", "replace") if head[1] == b"blob" else None)
        i += size + 1
    return out


def by_branch(names: Names, repo: str, base: str, branch: dict, every: bool = False) -> dict:
    """{"nodes": what the branch adds, "edges": their links}. A new file that declares something
    is a node too, to hold it. Links to and from code are found by name. With `every`: all links
    from the files that the branch changes, not only those of what it adds."""
    ref = branch["ref"]
    changed = _changed_files(repo, base, ref)
    if not changed:
        return {"nodes": [], "edges": []}
    fork = subprocess.run(["git", "merge-base", base, ref], cwd=repo, check=True, capture_output=True,
                          text=True).stdout.strip()
    texts = iter(_contents(repo, [s for old, new in changed for s in (f"{fork}:{old or new}", f"{ref}:{new}")]))
    nodes, edges, read_files, fresh, used = {}, set(), [], defaultdict(list), set()
    for old, path in changed:
        before, now = next(texts), next(texts)
        source = read(path, now) if now is not None else None
        was = read(old, before) if old and before is not None else None
        if source is None or (old and was is None):
            continue  # not code, or one side does not parse: nothing certain to say
        f = File(old or path, path, source)
        group = names.group(f.old, source.lang)
        had = {plain(d.name) for d in was.decls} if was else set()
        # The base can have it too by now, from another branch.
        merged = {plain(n.name) for p in {f.old, path} for n in names.in_file.get(p, ())} - had
        new = {id(d) for d in new_in(was, source) if plain(d.name) not in merged}
        file_id = next((i for i in ("file:" + f.old, "file:" + path) if i in names.graph.nodes), None)
        if not file_id and new:
            file_id = f"new:{branch['name']}:{path}"
            nodes[file_id] = Node(file_id, path.rsplit("/", 1)[-1], "file", source.lang, path, group=group)
        for d in source.decls:
            if id(d) in new:
                nid, n = f"new:{branch['name']}:{path}:{d.name}", 1
                while nid in used:
                    n += 1
                    nid = f"new:{branch['name']}:{path}:{d.name}~{n}"
                used.add(nid)
                node = nodes[nid] = Node(nid, d.name, d.kind, source.lang, path, d.line, d.end, d.doc, group)
                if d.kind not in NOT_LINKED:
                    fresh[family(source.lang), short(d.name)].append(node)
                up = [o for o in f.owners if o[1] and o[0].line <= d.line and d.end <= o[0].end]
                edges.add((up[-1][1] if up else file_id, nid, "contains", "exact"))
                f.owners.append((d, nid))
            else:
                known = names.at(f.old, d)
                f.owners.append((d, known.id if known else None))
        read_files.append((f, group, file_id))
    if not nodes and not every:
        return {"nodes": [], "edges": []}
    for f, group, file_id in read_files:
        edges |= {(s, d, kind, "name") for s, d, kind in links(f, names, fresh, group, file_id, every)}
    return {"nodes": [asdict(n) for n in nodes.values()], "edges": sorted(list(e) for e in edges)}
