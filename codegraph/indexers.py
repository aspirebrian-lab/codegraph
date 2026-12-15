"""C#, TypeScript and Python through their SCIP indexers: links from the compiler, not by name.

* C#: `scip-dotnet` on the repository's solution. It does not say where a body ends, so that is
  read from the source (`csharp_end`).
* TypeScript (and JavaScript in a project with a `tsconfig.json`): `scip-typescript`.
* Python: the nodes come from `python.py`; `scip-python`, when installed, adds exact links.

Ids hold the file and the dotted name (`js:src/cart.ts:Cart.add`), the same with or without the
tool. A symbol defined in more files (a `partial` class) gets a node in each.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from bisect import bisect_right
from pathlib import Path

from . import files as files_mod, javascript, scip
from .graph import Graph, Node

INSTALL = {
    "rust-analyzer": "rustup component add rust-analyzer",
    "scip-dotnet": "dotnet tool install --global scip-dotnet",
    "scip-typescript": "npm install -g @sourcegraph/scip-typescript",
    "scip-python": "npm install -g @sourcegraph/scip-python",
}
VALUE = re.compile(r"\s*(?::[^=;\n]{1,300})?=(?![=>])\s*(?:async\b\s*)?")
# What an install command needs first, and where a person gets it.
NEEDS = {
    "dotnet": "the .NET SDK: https://dotnet.microsoft.com/download",
    "npm": "Node.js: https://nodejs.org",
    "rustup": "Rust: https://rustup.rs",
}
TIMEOUT = 1800
SOLUTION = (".sln", ".slnx")


HOMES = {"scip-dotnet": ".dotnet/tools", "rust-analyzer": ".cargo/bin", "rustup": ".cargo/bin"}


def find(tool: str):
    """The path of a tool, or None. `dotnet tool` and rustup install outside PATH on many machines."""
    hit = shutil.which(tool)
    if not hit and tool in HOMES:
        hit = next((str(p) for p in (Path.home() / HOMES[tool] / n for n in (tool, tool + ".exe")) if p.is_file()), None)
    if hit and tool == "rust-analyzer" and not _answers(hit):
        return None  # rustup's stand-in, without the component
    return hit


def _answers(path: str) -> bool:
    try:
        return subprocess.run([path, "--version"], stdin=subprocess.DEVNULL, capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def install(tool: str, repo: Path):
    """Installs one tool with its own package manager. None when it worked, else what went wrong."""
    command = INSTALL[tool].split()
    program = find(command[0])
    if not program:
        return f"needs {NEEDS[command[0]]}"
    # rustup picks the repository's toolchain; the others never read the repository's settings.
    cwd = repo if command[0] == "rustup" else Path.home()
    try:
        done = subprocess.run([program, *command[1:]], cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=600)
    except (OSError, subprocess.TimeoutExpired) as err:
        return f"`{INSTALL[tool]}` failed ({type(err).__name__})"
    if done.returncode or not find(tool):
        lines = [x.strip() for x in done.stdout.decode("utf-8", "replace").splitlines() if x.strip()]
        why = next((x for x in lines if "error" in x.lower()), lines[-1] if lines else "no output")
        return f"`{INSTALL[tool]}` failed: {why[:200]}"
    return None


def _run(cmd, repo: Path, out: Path, lang: str, log):
    """Runs an indexer; returns what it printed, or None when it made no index."""
    if out.exists():
        out.unlink()
    try:
        done = subprocess.run(cmd, cwd=repo, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as err:
        log(f"  {lang}: {Path(cmd[0]).name} failed ({type(err).__name__}); skipped")
        return None
    text = done.stdout.decode("utf-8", "replace")
    if done.returncode or not out.exists() or not out.stat().st_size:  # a crash can leave half an index
        last = next((x.strip() for x in reversed(text.splitlines()) if x.strip()), "no output")
        log(f"  {lang}: {Path(cmd[0]).name} failed ({last[:160]}); skipped")
        return None
    return text


def _index_file(cache: Path, lang: str) -> Path:
    """Its own file per process: the start page and a terminal can scan at the same time."""
    return cache / f"{lang}-{os.getpid()}.scip"


def _read(out: Path, lang: str, log):
    """The documents of an index, or None when it is damaged. The file is removed."""
    try:
        return scip.read(str(out))
    except (IndexError, ValueError) as err:
        log(f"  {lang}: the index is damaged ({type(err).__name__}); skipped")
        return None
    finally:
        out.unlink()


# ---- symbols ------------------------------------------------------------------------------

DESCRIPTOR = re.compile(r"(?:\((?P<param>`(?:[^`]|``)*`|[^)]*)\)|\[(?P<tparam>`(?:[^`]|``)*`|[^\]]*)\]"
                        r"|(?P<name>`(?:[^`]|``)*`|[\w$+\-]*)(?P<end>\((?P<nth>[\w+\-$]*)\)\.|[/#.:!]))")


def parts(symbol: str) -> list:
    """[(name, suffix, overload)] of a SCIP symbol; suffix is one of `/ # . () : ! param tparam`."""
    out, tail, i = [], symbol.split(" ", 4)[-1], 0
    while i < len(tail):
        m = DESCRIPTOR.match(tail, i)
        if not m or m.end() == i:
            return []
        i = m.end()
        if m.group("param") is not None:
            out.append((m.group("param"), "param", ""))
        elif m.group("tparam") is not None:
            out.append((m.group("tparam"), "tparam", ""))
        else:
            name = m.group("name")
            name = name[1:-1].replace("``", "`") if name.startswith("`") else name
            end = m.group("end")
            out.append((name, "()" if end.startswith("(") else end, m.group("nth") or ""))
    return out


def qualified(symbol: str):
    """(dotted name, suffix, overload) of a type or member, None for anything else: a module, a
    parameter, something local to a function."""
    ps = parts(symbol)
    inner = [p for p in ps if p[1] != "/"]
    if not inner or any(p[1] not in ("#", ".", "()") for p in inner) or any(p[1] == "()" for p in inner[:-1]):
        return None
    names = [re.sub(r"^<(?:get|set)>", "", p[0]) for p in inner]
    if names[-1] in (".ctor", ".cctor", "<constructor>"):
        names[-1] = names[-2] if names[-1] != "<constructor>" and len(names) > 1 else "constructor"
    return ".".join(names), inner[-1][1], inner[-1][2]


def is_module(symbol: str) -> bool:
    return symbol.endswith("/") and not symbol.startswith("local ")


# ---- where a C# declaration ends -----------------------------------------------------------

_QUOTE = re.compile(r'[$@]*"+')
_CHAR = re.compile(r"'(?:\\[^\n]{1,10}?|[^'\\\n])'")


def _string_end(t: str, i: int) -> int:
    """Just after the C# string that starts at `i`: plain, verbatim, interpolated or raw."""
    m = _QUOTE.match(t, i)
    lead, n = m.group().rstrip('"'), m.group().count('"')
    if n >= 3:
        if n >= 6 and "\n" not in m.group() and n % 2 == 0:
            return m.end()  # an empty raw string
        j = t.find('"' * n, m.end())
        if j < 0:
            return len(t)
        while t[j + n:j + n + 1] == '"':
            j += 1
        return j + n
    if n == 2 and not ("@" in lead and t[m.end():m.end() + 1] == '"'):
        return m.end()
    j = i + len(lead) + 1
    while j < len(t):
        c = t[j]
        if c == '"':
            if "@" in lead and t[j + 1:j + 2] == '"':
                j += 2
                continue
            return j + 1
        if c == "\\" and "@" not in lead:
            j += 2
        elif c == "\n" and "@" not in lead:
            return j
        elif c == "{" and "$" in lead:
            if t[j + 1:j + 2] == "{":
                j += 2
                continue
            j += 1
            depth = 1
            while j < len(t) and depth:
                if _QUOTE.match(t, j):
                    j = _string_end(t, j)
                    continue
                if t[j] == "\n" and "@" not in lead:
                    return j
                depth += {"{": 1, "}": -1}.get(t[j], 0)
                j += 1
        else:
            j += 1
    return len(t)


_CS_TOKEN = re.compile(r"""//[^\n]*|/\*.*?(?:\*/|\Z)|[$@]*"|'|^[ \t]*\#[^\n]*""", re.S | re.M)


def blank_csharp(t: str, strings=None) -> str:
    """The code with comments, strings, characters and `#` lines blanked, lines kept. Plain
    strings are added to `strings` as (value, offset)."""
    out, i = [], 0
    while True:
        m = _CS_TOKEN.search(t, i)
        if not m:
            out.append(t[i:])
            return "".join(out)
        s, e = m.start(), m.end()
        if t[e - 1] == '"' and t[s] in '$@"':
            e = _string_end(t, s)
            if strings is not None and t[s:s + 3] != '"""' and t[s:s + 2] in ('"' + t[s + 1:s + 2], '@"'):
                strings.append((t[s:e].lstrip("@")[1:-1], s))
        elif t[s] == "'":
            c = _CHAR.match(t, s)
            e = c.end() if c else s + 1
        out.append(t[i:s])
        out.append(re.sub(r"[^\n]", " ", t[s:e]))
        i = e


def csharp_end(code: str, i: int, suffix: str, pairs: dict) -> int:
    """Where the declaration ends whose name ends at `i`: at the `}` of its body, or at `;`.
    `suffix` is the SCIP one, or `,` for an enum member, which ends at a comma."""
    value = False  # past `=` or `=>`: only `;` ends it
    while i < len(code):
        c = code[i]
        if c == "{" and not value:
            i = pairs.get(i, len(code))
            k = javascript.SPACE.match(code, i).end()
            if suffix != "." or code[k:k + 1] != "=":
                return i
            value = True  # `{ get; } = new();`
        elif c in "([{":
            i = pairs.get(i, len(code))
        elif c == ";":
            return i + 1
        elif c in "})" or (c == "," and (suffix == "," or (suffix == "." and not value))):
            while code[i - 1].isspace():
                i -= 1
            return i  # an enum member, or one field of several
        elif c == "=":
            value = True
            i += 1
        else:
            i += 1
    return len(code)


# ---- graph ---------------------------------------------------------------------------------

class _Source:
    """One source file: its text, blanked, with positions as offsets."""

    def __init__(self, path: Path, lang: str):
        text = path.read_bytes().decode("utf-8-sig", "replace").replace("\r\n", "\n")
        self.strings = []  # [(value, offset)]
        if lang == "csharp":
            self.code = blank_csharp(text, self.strings)
        else:
            self.code, self.strings = javascript.scan(text)
        self.starts = [0] + [m.end() for m in re.finditer("\n", self.code)]
        self.pairs = javascript._pairs(self.code)
        self.opens = {b: a for a, b in self.pairs.items()}
        self.lang = lang
        self.functions = {} if lang == "csharp" else {
            d[4]: d for d in javascript.declarations(self.code) if d[1] != "class"}

    def at(self, line: int, col: int) -> int:
        return min(self.starts[line] + col, len(self.code)) if line < len(self.starts) else len(self.code)

    def pos(self, offset: int):
        line = bisect_right(self.starts, offset) - 1
        return line, offset - self.starts[line]

    def line(self, n: int) -> str:
        end = self.starts[n + 1] if n + 1 < len(self.starts) else len(self.code)
        return self.code[self.starts[n]:end].strip()

    def span(self, occ: dict, suffix: str):
        """(start line, col, end line, col, is a function) of a definition, its body included."""
        sl, sc, _, ec = _range(occ["range"])
        name = self.at(sl, sc)
        if self.lang == "csharp":
            end = csharp_end(self.code, self.at(sl, ec), suffix, self.pairs)
            first = sl
            while first and self.line(first - 1).endswith("]"):  # its attributes, also over more lines
                close = self.code.rindex("]", 0, self.starts[first]) + 1
                top = self.pos(self.opens[close])[0] if close in self.opens else first
                if top >= first or not self.line(top).startswith("["):
                    break
                first = top
            return (first, 0, *self.pos(end), suffix == "()")
        function = self.functions.get(name)
        if occ["enclosing"]:
            a, b, c, d = _range(occ["enclosing"])
            a, b = min((a, b), (sl, sc))
            return a, b, c, d, suffix == "()" or bool(function)
        if function:
            return (*self.pos(function[2]), *self.pos(function[3]), True)
        value = suffix == "." and VALUE.match(self.code, self.at(sl, ec))
        end = value and javascript.function_value(self.code, value.end(), self.pairs)
        if end:  # `remove = (name) => {...}` in a class
            return (sl, sc, *self.pos(end), True)
        return (sl, sc, *self.pos(javascript._statement_end(self.code, self.at(sl, ec), self.pairs)), suffix == "()")


def _range(r):
    return (r[0], r[1], r[2], r[3]) if len(r) == 4 else (r[0], r[1], r[0], r[2])


def project_group(repo: Path, rel: str, known: dict) -> str:
    """The C# project a file is in (its nearest `.csproj`), else the top folder."""
    folder = rel.rsplit("/", 1)[0] if "/" in rel else ""
    while True:
        if folder in known:
            return known[folder]
        if not folder:
            return files_mod.group_of(rel)
        folder = folder.rsplit("/", 1)[0] if "/" in folder else ""


def add(graph: Graph, repo: Path, docs: list, langs: dict, prefix: str, group) -> int:
    """Nodes and links of SCIP documents. `langs`: suffix -> language; returns the file count."""
    tracked = set(files_mod.tracked(repo))
    defined, owners, sources = {}, {}, {}   # symbol -> [node id]; file -> spans; file -> _Source
    partial, enums, modules, implements = set(), set(), {}, []
    members = {}  # type -> {property or field: node id}
    for doc in docs:
        rel = doc["path"].replace("\\", "/")
        lang = langs.get(os.path.splitext(rel)[1].lower())
        if rel not in tracked or not lang or rel in sources:
            continue  # generated (obj/), outside the repository, or in two projects
        try:
            src = sources[rel] = _Source(repo / rel, lang)
        except OSError:
            continue
        g = group(rel)
        fid = graph.file_node(rel, lang, g)
        signatures = {}
        for info in doc["symbols"]:
            signatures.setdefault(info["symbol"], []).append(info)
        spans, found, stack = [], {}, []  # stack: the declarations around the current one
        for occ in sorted((o for o in doc["occurrences"] if o["roles"] & 1), key=lambda o: o["range"]):
            sym = occ["symbol"]
            if is_module(sym):
                modules[sym] = fid
                continue
            q = qualified(sym)
            if not q:
                continue
            name, suffix, nth = q
            seen = found.setdefault(sym, [])
            infos = signatures.get(sym) or [{"doc": "", "implements": []}]
            info = infos[len(seen)] if len(seen) < len(infos) else infos[0]
            word = re.search(r"\b(class|interface|struct|record|enum|delegate|event)\b", info["doc"])
            word = word.group(1) if word else ""
            if word == "event":
                suffix = "."  # scip-dotnet writes an event like a type
            outer, _, short = name.rpartition(".")
            if lang == "csharp" and outer in enums:
                suffix = ","
            sl, sc, el, ec, function = src.span(occ, suffix)
            if seen and function and lang != "csharp":
                # TypeScript overloads: one function, from its first signature to its body.
                k = next(k for k, x in enumerate(spans) if x[4] == seen[0])
                spans[k] = (*spans[k][:2], *max(spans[k][2:4], (el, ec)), seen[0])
                graph.nodes[seen[0]].end = spans[k][2] + 1
                continue
            while stack and stack[-1][0] <= (sl, sc):
                stack.pop()
            parent = next((x for x in reversed(stack) if x[1] == outer), None) if outer else None
            base = (parent[2] + "." if parent else outer + "." if outer else "") + short
            base += nth if nth.startswith("+") else ""
            generic = re.match(r"\s*<([^<>(){};]*)>", src.code[src.at(_range(occ["range"])[2], _range(occ["range"])[3]):][:200])
            nid, n = f"{prefix}:{rel}:{base}", 1
            if nid in graph.nodes and generic and lang == "csharp":  # `Result` next to `Result<T>`
                base += f"`{generic.group(1).count(',') + 1}"
                nid = f"{prefix}:{rel}:{base}"
            while nid in graph.nodes:  # declared again in this file
                n += 1
                nid = f"{prefix}:{rel}:{base}~{n}"
            if word == "enum":
                enums.add(name)
            seen.append(nid)
            kind = ("function" if function else
                    "field" if suffix in ".," and outer else
                    "class" if word == "class" else "type" if suffix == "#" else "const")
            graph.add(Node(nid, name + "()" if function else name, kind, lang, rel, sl + 1, el + 1, "", g))
            graph.link(parent[3] if parent else fid, nid, "contains")
            defined.setdefault(sym, []).append(nid)
            spans.append((sl, sc, el, ec, nid))
            stack.append(((el, ec), name, nid.split(":", 2)[2], nid))
            if suffix == "#" and re.search(r"\bpartial\b", src.line(occ["range"][0])):
                partial.add(sym)
            implements += [(b, sym, nid) for b in info["implements"]]
            if kind == "field" and parent:
                members.setdefault(parent[3], {})[short] = nid
        owners[rel] = sorted(spans, key=lambda x: (x[0], x[1], -x[2], -x[3]))
        find_owner = _owner(owners[rel])
        for value, at in src.strings:  # for the files that code names (loads.py)
            graph.refs.setdefault(find_owner(*src.pos(at)) or fid, set()).add(value)

    def targets(sym, rel):
        hit = defined.get(sym)
        if hit:
            if len(hit) == 1 or sym in partial:
                return hit, "exact"
            # scip-dotnet drops the outer namespace, so two types can share a symbol: the one in
            # this file, else in this project, else any of them.
            near = ([i for i in hit if graph.nodes[i].file == rel]
                    or [i for i in hit if graph.nodes[i].group == graph.nodes["file:" + rel].group])
            csharp = graph.nodes[hit[0]].lang == "csharp"  # TypeScript merges them: all are meant
            return near or hit, "name" if csharp else "exact"
        # A property that a C# record declares in its header has no definition of its own.
        owner, _, member = sym.rpartition("#")
        if member.endswith(".") and "(" not in member:
            own = defined.get(owner + "#", [])  # a partial one has generated members too (XAML): skip
            return (own if len(own) == 1 and owner + "#" not in partial else []), "exact"
        return [], "exact"

    constructors = {}
    for sym, ids in defined.items():
        if re.search(r"#`(?:\.ctor|<constructor>)`\([^)]*\)\.$", sym):
            constructors.setdefault(sym[:sym.rfind("#") + 1], []).extend(ids)

    for doc in docs:
        rel = doc["path"].replace("\\", "/")
        if rel not in owners:
            continue
        src, fid, find_owner = sources[rel], "file:" + rel, _owner(owners[rel])
        for occ in doc["occurrences"]:
            sym = occ["symbol"]
            if occ["roles"] & 1 or sym.startswith("local "):
                continue
            line, col = occ["range"][0], occ["range"][1]
            if sym in modules:
                graph.link(fid, modules[sym], "uses", "exact")  # an import
                continue
            ids, how = targets(sym, rel)
            if not ids:
                continue
            owner = find_owner(line, col) or fid
            for nid in ids:
                calls = graph.nodes[nid].kind == "function" and owner != fid
                graph.link(owner, nid, "calls" if calls else "uses", how)
            if sym in constructors:
                at = src.at(line, col)
                if re.search(r"\bnew\s+(?:[\w.]+\.)?$", src.code[max(0, at - 200):at]):
                    for nid in constructors[sym]:
                        graph.link(owner, nid, "calls", how)
    # Who calls an interface or base method can end up in each implementation of it.
    for base, sym, nid in implements:
        for b in defined.get(base, ()):
            kinds = graph.nodes[b].kind, graph.nodes[nid].kind
            if kinds == ("function", "function"):
                graph.link(b, nid, "calls", "exact")
            elif kinds[0] == "type":  # scip-dotnet says this of methods only: properties by their name
                for name, prop in members.get(b, {}).items():
                    for t in defined[sym]:
                        if name in members.get(t, {}):
                            graph.link(prop, members[t][name], "uses", "exact")
    return len(owners)


def _owner(spans: list):
    """A function (line, col) -> id of the innermost span, for spans sorted by start."""
    starts, up = [(s[0], s[1]) for s in spans], []
    for k, s in enumerate(spans):
        p = k - 1
        while p >= 0 and (spans[p][2], spans[p][3]) < (s[2], s[3]):
            p = up[p]
        up.append(p)

    def find_owner(line, col):
        k = bisect_right(starts, (line, col)) - 1
        while k >= 0 and (line, col) >= (spans[k][2], spans[k][3]):
            k = up[k]
        return spans[k][4] if k >= 0 else None
    return find_owner


# ---- one per language ----------------------------------------------------------------------

def _own(repo: Path) -> list:
    """The tracked files, without sample projects that only tests use."""
    return [r for r in files_mod.tracked(repo)
            if not {"fixtures", "__fixtures__", "testdata"} & set(r.lower().split("/")[:-1])]


def csharp_projects(repo: Path) -> list:
    """What to index: the solutions that together hold the most projects, else every project."""
    tracked = _own(repo)
    solutions = []
    for rel in tracked:
        if rel.lower().endswith(SOLUTION):
            text = (repo / rel).read_text(encoding="utf-8-sig", errors="replace")
            holds = {p.replace("\\", "/").rsplit("/", 1)[-1].lower() for p in re.findall(r'"([^"\n]+\.csproj)"', text)}
            solutions.append((rel.count("/"), rel, holds))
    chosen, have = [], set()
    while True:
        best = max(solutions, key=lambda s: (len(s[2] - have), -s[0], s[1]), default=None)
        if not best or not best[2] - have:
            break
        chosen.append(best[1])
        have |= best[2]
    return chosen or [r for r in tracked if r.lower().endswith(".csproj")]


def has_csharp(repo: Path) -> bool:
    return any(r.lower().endswith(".cs") for r in _own(repo))


def csharp(graph: Graph, repo: Path, cache: Path, log=print) -> bool:
    tool = find("scip-dotnet")
    if not tool:
        log(f"  csharp: scip-dotnet not found ({INSTALL['scip-dotnet']}); skipped")
        return False
    projects = csharp_projects(repo)
    if not projects:
        log("  csharp: no .sln, .slnx or .csproj; files only")
        return True
    out = _index_file(cache, "csharp")
    log(f"  csharp: scip-dotnet {' '.join(projects[:3])} ...")
    text = _run([tool, "index", *projects, "--output", str(out), "--working-directory", str(repo)],
                repo, out, "csharp", log)
    docs = None if text is None else _read(out, "csharp", log)
    if docs is None:
        return False
    known = {}
    for rel in files_mod.tracked(repo):
        if rel.lower().endswith(".csproj"):
            folder, _, name = rel.rpartition("/")
            known[folder] = name[:-7]
    edges = len(graph.edges)
    n = add(graph, repo, docs, {".cs": "csharp"}, "cs", lambda rel: project_group(repo, rel, known))
    broken = sorted({re.split(r"[/\\]", p)[-1][:-7] for p in re.findall(r"processing the file '([^'\n]+\.csproj)'", text)})
    if broken:
        log(f"  csharp: {', '.join(broken)} loaded with errors on this machine; links in it can be missing")
    log(f"  csharp: {n} files, {len(graph.edges) - edges} links")
    return n > 0


def typescript_projects(repo: Path) -> list:
    """The folders with a `tsconfig.json` (or `jsconfig.json`)."""
    return sorted({r.rpartition("/")[0] or "." for r in _own(repo)
                   if r.rsplit("/", 1)[-1] in ("tsconfig.json", "jsconfig.json")})


def typescript(graph: Graph, repo: Path, cache: Path, log=print) -> bool:
    tool = find("scip-typescript")
    if not tool:
        log(f"  typescript: scip-typescript not found ({INSTALL['scip-typescript']}); links by name")
        return False
    out = _index_file(cache, "typescript")
    log("  typescript: scip-typescript ...")
    if _run([tool, "index", "--no-progress-bar", "--cwd", str(repo), "--output", str(out),
             *typescript_projects(repo)], repo, out, "typescript", log) is None:
        return False
    docs = _read(out, "typescript", log)
    if docs is None:
        return False
    langs = {s: lang for s, lang in javascript.SUFFIXES.items() if s not in (".html", ".htm")}
    edges = len(graph.edges)
    n = add(graph, repo, docs, langs, "js", files_mod.group_of)
    log(f"  typescript: {n} files, {len(graph.edges) - edges} links")
    return n > 0


def python_links(graph: Graph, repo: Path, cache: Path, log=print) -> bool:
    """Adds scip-python's exact links between the nodes `python.py` made, when it is installed."""
    tool = find("scip-python")
    if not tool:
        log(f"  python: fewer exact links without scip-python ({INSTALL['scip-python']})")
        return False
    out, env = _index_file(cache, "python"), cache / "python-env.json"
    env.write_text("[]", encoding="utf-8")  # do not look at the packages installed on this machine
    if _run([tool, "index", "--quiet", "--cwd", str(repo), "--project-name", "repo", "--project-version", "0",
             "--environment", str(env), "--output", str(out)], repo, out, "python", log) is None:
        return False
    docs = _read(out, "python", log)
    if docs is None:
        return False
    before = len(graph.edges)
    merge_python(graph, docs)
    log(f"  python: {len(graph.edges) - before:+d} links with scip-python")
    return True


def merge_python(graph: Graph, docs: list) -> None:
    at, spans = {}, {}
    for n in graph.nodes.values():
        if n.lang == "python" and n.line:
            at[n.file, n.line, n.name.rstrip("()").rsplit(".", 1)[-1]] = n.id
            spans.setdefault(n.file, []).append((n.line - 1, 0, n.end, 0, n.id))
    defined = {}
    for doc in docs:
        rel = doc["path"].replace("\\", "/")
        for occ in doc["occurrences"]:
            q = occ["roles"] & 1 and _last_name(occ["symbol"])
            nid = q and at.get((rel, occ["range"][0] + 1, q))
            if nid:
                defined[occ["symbol"]] = nid
    for doc in docs:
        rel = doc["path"].replace("\\", "/")
        fid = "file:" + rel
        if fid not in graph.nodes:
            continue
        find_owner = _owner(sorted(spans.get(rel, []), key=lambda s: (s[0], s[1], -s[2], -s[3])))
        for occ in doc["occurrences"]:
            target = defined.get(occ["symbol"])
            if occ["roles"] & 1 or not target:
                continue
            src = find_owner(occ["range"][0], occ["range"][1]) or fid
            # One link per pair: the adapter's own stays when it is exact already.
            same = [(src, target, k, "name") for k in ("calls", "uses") if (src, target, k, "name") in graph.edges]
            kind = same[0][2] if same else "calls" if graph.nodes[target].kind == "function" else "uses"
            if any((src, target, k, "exact") in graph.edges for k in ("calls", "uses")):
                continue
            graph.edges.difference_update(same)
            graph.link(src, target, kind, "exact")


def _last_name(symbol: str) -> str:
    ps = [] if symbol.startswith("local ") else parts(symbol)
    return ps[-1][0] if ps and ps[-1][1] in ("#", "()") else ""
