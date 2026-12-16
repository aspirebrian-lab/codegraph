"""JavaScript and TypeScript by name, also inside `<script>` blocks of HTML pages.

No tools needed. The code is scanned once: comments, strings, templates and regex literals
are blanked (so a brace or quote inside them cannot confuse the rest), keeping every line
where it was. Then:

* nodes: functions (`function f`, `const f = (...) =>`), classes and their methods, with a
  dotted name when nested (`draw.ring()`, `Box.put()`);
* edges: a bare call `f(...)` links to the one function of that name, in the same file
  first, marked as found by name. Calls on an object (`x.f()`) are not linked.

Strings found in the code go to `graph.refs`, so `loads.py` can link code to the files it names.
"""
from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from pathlib import Path

from . import files as files_mod
from .graph import Graph, Node

SUFFIXES = {".js": "javascript", ".mjs": "javascript", ".cjs": "javascript", ".jsx": "javascript",
            ".html": "javascript", ".htm": "javascript", ".ts": "typescript", ".tsx": "typescript"}
KEYWORDS = {"if", "for", "while", "switch", "catch", "function", "return", "with", "do", "else",
            "new", "typeof", "await", "yield", "super", "import", "export", "delete", "void", "in", "of"}
NAME = r"[A-Za-z_$][\w$]*"
TYPES = r"(?:<[^(){};]{0,200}>)?"  # `<T extends U>`
FUNC = re.compile(rf"\b(?:async\s+)?function\s*\*?\s*({NAME})\s*{TYPES}\(")
ASSIGN = re.compile(rf"(?:\b(?:const|let|var)\s+({NAME})\s*(?::[^=;\n]{{1,300}})?|,\s*({NAME})\s*)=(?![=>])\s*(?:async\b\s*)?")
ANON = re.compile(rf"function\b\s*\*?\s*(?:{NAME})?\s*{TYPES}\(")
PARAM = re.compile(rf"{NAME}\s*=>")
ARROW = re.compile(r"\s*(?::[^=;\n]{1,300})?=>")
CLASS = re.compile(rf"\bclass\s+({NAME})[^{{;]{{0,500}}\{{")
METHOD = re.compile(rf"(?m)^[ \t]*(?:(?:static|async|get|set|public|private|protected|override)\s+)*({NAME})\s*{TYPES}\(")
SPACE = re.compile(r"\s*")
CALL = re.compile(rf"(?<![\w$.])({NAME})\s*\(")
SCRIPT = re.compile(r"<script\b([^>]*)>(.*?)</script>", re.S | re.I)
MAX_CHARS = 1_500_000
REGEX_BEFORE = set("(,=:[!&|?{};+-*%<>~^")


def files(repo: Path) -> list:
    return [r for r in files_mod.tracked(repo)
            if Path(r).suffix.lower() in SUFFIXES and not r.endswith(".min.js") and not r.endswith(".d.ts")]


def _blank(text: str) -> str:
    return re.sub(r"[^\n]", " ", text)


def script_only(html: str) -> str:
    """The HTML with everything but its inline scripts blanked, lines kept."""
    out, last = [], 0
    for m in SCRIPT.finditer(html):
        if re.search(r"\bsrc\s*=", m.group(1)):
            continue
        out.append(_blank(html[last:m.start(2)]))
        out.append(m.group(2))
        last = m.end(2)
    out.append(_blank(html[last:]))
    return "".join(out)


def scan(text: str):
    """(code with comments, strings, template text and regexes blanked; [(string, offset)]).
    The code inside `${...}` of a template is kept, also when templates are nested."""
    out, strings, i, n = [], [], 0, len(text)
    prev = ""      # the last code character that is not white space
    word = ""      # the last word, for `return /re/`
    stack = [["code", 0]]  # ["code", open braces] or ["template", start, plain?]
    while i < n:
        c, two, top = text[i], text[i:i + 2], stack[-1]
        if top[0] == "template":
            if c == "\\":
                out.append(_blank(two)); i += 2
            elif c == "`":
                if top[2]:
                    strings.append((text[top[1] + 1:i], top[1]))
                stack.pop(); out.append(" "); i += 1; prev, word = "s", ""
            elif two == "${":
                top[2] = False
                stack.append(["code", 0]); out.append("  "); i += 2; prev, word = "(", ""
            else:
                out.append(_blank(c)); i += 1
            continue
        if two in ("//", "/*"):
            j = text.find("\n" if two == "//" else "*/", i + 2)
            j = n if j < 0 else j if two == "//" else j + 2
            out.append(_blank(text[i:j])); i = j
            continue
        if c == "`":
            stack.append(["template", i, True]); out.append(" "); i += 1
            continue
        if c in "'\"":
            j = i + 1
            while j < n and text[j] != c and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            j = min(j + 1, n)
            strings.append((text[i + 1:j - 1], i))
            out.append(_blank(text[i:j])); i = j; prev, word = "s", ""
            continue
        if c == "/" and (prev in REGEX_BEFORE or prev == "" or word in ("return", "typeof", "case")):
            j, klass = i + 1, False
            while j < n and text[j] != "\n":
                if text[j] == "\\":
                    j += 2
                    continue
                if text[j] == "/" and not klass:
                    break
                klass = text[j] == "[" or (klass and text[j] != "]")
                j += 1
            if j < n and text[j] == "/":
                j += 1
                while j < n and text[j].isalpha():
                    j += 1
                out.append(_blank(text[i:j])); i = j; prev, word = "r", ""
                continue
        if c == "{":
            top[1] += 1
        elif c == "}":
            if top[1] == 0 and len(stack) > 1:  # closes `${`
                stack.pop(); out.append(" "); i += 1
                continue
            top[1] -= 1
        out.append(c)
        if not c.isspace():
            prev = c
            joined = i > 0 and not text[i - 1].isspace()
            word = (word if joined else "") + c if (c.isalnum() or c in "_$") else ""
        i += 1
    return "".join(out), strings


def _pairs(code: str) -> dict:
    """{index of an opening bracket: index just after the one that closes it}."""
    out, stacks = {}, {")": [], "]": [], "}": []}
    closer = {"(": ")", "[": "]", "{": "}"}
    for m in re.finditer(r"[()\[\]{}]", code):
        ch = m.group()
        if ch in closer:
            stacks[closer[ch]].append(m.start())
        elif stacks[ch]:
            out[stacks[ch].pop()] = m.end()
    return out


def _statement_end(code: str, i: int, pairs: dict) -> int:
    """For `x => expr`: the end of the expression, at `;` or a line end outside brackets."""
    while i < len(code):
        ch = code[i]
        if ch in "([{":
            i = pairs.get(i, len(code))
        elif ch in ")]},;\n":
            return i
        else:
            i += 1
    return len(code)


def _body(code: str, paren: int, pairs: dict):
    """Where the body starts (its `{`) of a function whose parameters open at `paren`, past a
    TypeScript return type; None when it has none (an overload, an abstract method, a call)."""
    i = SPACE.match(code, pairs.get(paren, len(code))).end()
    if i >= len(code) or code[i] not in "{:":
        return None
    if code[i] == "{":
        return i
    i, last, stop = i + 1, ":", i + 2000
    while i < min(len(code), stop):
        ch = code[i]
        open_type = last in (":", "|", "&", "=>")  # the type goes on
        if ch == "\n":
            k = SPACE.match(code, i).end()
            if not open_type and code[k:k + 1] not in ("{", "|", "&"):
                return None
            i = k
            continue
        if ch == "{" and not open_type:
            return i
        if ch in "([{":
            i = pairs.get(i, len(code))
            last = ")"
            continue
        if ch in ";})]":
            return None
        if not ch.isspace():
            last = "=>" if ch == ">" and code[i - 1] == "=" else ch
        i += 1
    return None


def function_value(code: str, k: int, pairs: dict):
    """Where the function ends that starts at `k` (`function (...) {`, `(...) =>`, `x =>`), or None."""
    def close(i):
        return pairs.get(i, len(code))

    anon, arrow = ANON.match(code, k), PARAM.match(code, k)
    if anon:
        brace = _body(code, anon.end() - 1, pairs)
        return None if brace is None else close(brace)
    if not arrow and code[k:k + 1] == "(":
        arrow = ARROW.match(code, close(k))
    if not arrow:
        return None
    k = SPACE.match(code, arrow.end()).end()
    return close(k) if code[k:k + 1] == "{" else _statement_end(code, k, pairs)


def declarations(code: str) -> list:
    """[(name, kind, start, end, name_at)] with start/end as offsets in `code`."""
    found, pairs = [], _pairs(code)

    def close(brace):
        return pairs.get(brace, len(code))

    for m in FUNC.finditer(code):
        brace = _body(code, m.end() - 1, pairs)
        if brace is not None:
            found.append([m.group(1), "function", m.start(), close(brace), m.start(1)])
    for m in ASSIGN.finditer(code):
        g, end = (1 if m.group(1) else 2), function_value(code, m.end(), pairs)
        if end is not None:
            found.append([m.group(g), "function", m.start(), end, m.start(g)])
    for m in CLASS.finditer(code):
        start_body = m.end() - 1
        end = close(start_body)
        found.append([m.group(1), "class", m.start(), end, m.start(1)])
        body = code[start_body + 1:end - 1]
        depth_at = _depths(body)
        for mm in METHOD.finditer(body):
            if mm.group(1) in KEYWORDS or depth_at[mm.start(1)] != 0:
                continue
            brace = _body(code, start_body + mm.end(), pairs)
            if brace is not None:
                at = start_body + 1 + mm.start(1)
                found.append([mm.group(1), "method", at, close(brace), at])
    return found


def nested(code: str) -> list:
    """The declarations in order of start, each with its dotted name (`qual`), its lines and the
    declaration around it (`up`)."""
    ends = [m.start() for m in re.finditer("\n", code)]
    nodes = []
    for name, kind, start, end, at in sorted(declarations(code), key=lambda d: (d[2], -d[3])):
        parent = nodes[-1] if nodes else None
        while parent and not (parent["start"] < start and end <= parent["end"]):
            parent = parent["up"]
        nodes.append({"name": name, "qual": (parent["qual"] + "." if parent else "") + name,
                      "kind": "class" if kind == "class" else "function", "start": start, "end": end, "at": at,
                      "line": bisect_left(ends, start) + 1, "last": bisect_left(ends, max(start, end - 1)) + 1,
                      "up": parent})
    return nodes


def _depths(body: str) -> list:
    depth, out = 0, []
    for ch in body:
        out.append(depth)
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
    return out


def bundled(text: str) -> bool:
    """Built or minified code: very large, or very long lines. It stays a file only."""
    return len(text) > MAX_CHARS or (len(text) > 20_000 and len(text) / (text.count("\n") + 1) > 500)


def build(graph: Graph, repo: Path, log=print) -> None:
    paths = [p for p in files(repo) if "file:" + p not in graph.nodes]  # the rest has exact links
    if not paths:
        return
    parsed = []  # (file id, code, declarations, their starts, {name: ids} of the file, strings)
    by_name = {}  # short name -> {node id}
    for n in graph.nodes.values():  # what scip-typescript found, for scripts that call it
        if n.id.startswith("js:") and n.kind in ("function", "class") and "." not in n.name:
            by_name.setdefault(n.name.rstrip("()"), set()).add(n.id)
    for rel in paths:
        try:
            text = (repo / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if bundled(text):
            continue  # files.py makes it a file node
        lang = SUFFIXES[Path(rel).suffix.lower()]
        if rel.lower().endswith((".html", ".htm")):
            text = script_only(text)
        code, strings = scan(text)
        group = files_mod.group_of(rel)
        fid = graph.file_node(rel, lang, group)
        # Innermost enclosing declaration gives the dotted name and the `contains` parent.
        nodes, own = nested(code), {}
        starts = [d["start"] for d in nodes]
        for d in nodes:
            nid = d["id"] = f"js:{rel}:{d['qual']}"
            graph.add(Node(nid, d["qual"] if d["kind"] == "class" else d["qual"] + "()", d["kind"],
                           lang, rel, d["line"], d["last"], "", group))
            graph.link(d["up"]["id"] if d["up"] else fid, nid, "contains")
            own.setdefault(d["name"], set()).add(nid)
            by_name.setdefault(d["name"], set()).add(nid)
        parsed.append((fid, code, nodes, starts, own, strings))

    def owner(nodes, starts, fid, pos):
        """The innermost declaration around `pos`, else the file."""
        k = bisect_right(starts, pos) - 1
        d = nodes[k] if k >= 0 else None
        while d and pos >= d["end"]:
            d = d["up"]
        return d["id"] if d else fid

    edges = len(graph.edges)
    for fid, code, nodes, starts, own, strings in parsed:
        names_at = {d["at"] for d in nodes}
        for m in CALL.finditer(code):
            name = m.group(1)
            if m.start(1) in names_at or name in KEYWORDS or name not in by_name:
                continue
            pick = own.get(name) or by_name[name]
            if len(pick) == 1:
                graph.link(owner(nodes, starts, fid, m.start()), next(iter(pick)), "calls", "name")
        for value, pos in strings:
            graph.refs.setdefault(owner(nodes, starts, fid, pos), set()).add(value)
    log(f"  javascript: {len(parsed)} files, {len(graph.edges) - edges} links (by name)")
