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
from pathlib import Path

from . import files as files_mod
from .graph import Graph, Node

SUFFIXES = {".js": "javascript", ".mjs": "javascript", ".cjs": "javascript", ".jsx": "javascript",
            ".html": "javascript", ".htm": "javascript", ".ts": "typescript", ".tsx": "typescript"}
KEYWORDS = {"if", "for", "while", "switch", "catch", "function", "return", "with", "do", "else",
            "new", "typeof", "await", "yield", "super", "import", "export", "delete", "void", "in", "of"}
NAME = r"[A-Za-z_$][\w$]*"
FUNC = re.compile(rf"\b(?:async\s+)?function\s*\*?\s*({NAME})\s*\(")
ARROW = re.compile(rf"(?:\b(?:const|let|var)\s+|,\s*)({NAME})\s*(?::[^=;\n]+)?=\s*(?:async\s+)?"
                   rf"(?:function\b[^(]*\(|\([^()]*\)\s*(?::[^=;\n]+)?=>|{NAME}\s*=>)")
CLASS = re.compile(rf"\bclass\s+({NAME})[^{{]*\{{")
METHOD = re.compile(rf"(?m)^[ \t]*(?:(?:static|async|get|set|public|private|protected)\s+)*({NAME})\s*\([^)]*\)\s*(?::[^{{]+)?\{{")
CALL = re.compile(rf"(?<![\w$.])({NAME})\s*\(")
SCRIPT = re.compile(r"<script\b([^>]*)>(.*?)</script>", re.S | re.I)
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


def _close(code: str, i: int) -> int:
    """The index just after the brace that closes the `{` at `i`."""
    depth = 0
    for j in range(i, len(code)):
        if code[j] == "{":
            depth += 1
        elif code[j] == "}":
            depth -= 1
            if depth == 0:
                return j + 1
    return len(code)


def _statement_end(code: str, i: int) -> int:
    """For `x => expr`: the end of the expression, at `;` or a line end outside brackets."""
    depth = 0
    for j in range(i, len(code)):
        ch = code[j]
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            if depth == 0:
                return j
            depth -= 1
        elif depth == 0 and ch in ",;\n":
            return j
    return len(code)


def declarations(code: str) -> list:
    """[(name, kind, start, end, name_at)] with start/end as offsets in `code`."""
    found = []
    for m in FUNC.finditer(code):
        brace = code.find("{", m.end())
        if brace >= 0:
            found.append([m.group(1), "function", m.start(), _close(code, brace), m.start(1)])
    for m in ARROW.finditer(code):
        rest = code[m.end():]
        if "=>" in m.group(0):
            k = m.end() + len(rest) - len(rest.lstrip())
            end = _close(code, k) if k < len(code) and code[k] == "{" else _statement_end(code, k)
        else:  # `= function (...) {`
            brace = code.find("{", m.end())
            end = _close(code, brace) if brace >= 0 else m.end()
        found.append([m.group(1), "function", m.start(), end, m.start(1)])
    for m in CLASS.finditer(code):
        start_body = m.end() - 1
        end = _close(code, start_body)
        found.append([m.group(1), "class", m.start(), end, m.start(1)])
        body = code[start_body + 1:end - 1]
        depth_at = _depths(body)
        for mm in METHOD.finditer(body):
            if mm.group(1) in KEYWORDS or depth_at[mm.start(1)] != 0:
                continue
            brace = start_body + 1 + mm.end() - 1
            found.append([mm.group(1), "method", start_body + 1 + mm.start(1), _close(code, brace),
                          start_body + 1 + mm.start(1)])
    return found


def _depths(body: str) -> list:
    depth, out = 0, []
    for ch in body:
        out.append(depth)
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
    return out


def build(graph: Graph, repo: Path, log=print) -> None:
    paths = files(repo)
    if not paths:
        return
    parsed = []  # (rel, fid, code, [decl dicts])
    by_name = {}  # short name -> [node id]
    for rel in paths:
        try:
            text = (repo / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        lang = SUFFIXES[Path(rel).suffix.lower()]
        if rel.lower().endswith((".html", ".htm")):
            text = script_only(text)
        code, strings = scan(text)
        group = files_mod.group_of(rel)
        fid = graph.file_node(rel, lang, group)
        decls = sorted(declarations(code), key=lambda d: (d[2], -d[3]))
        # Innermost enclosing declaration gives the dotted name and the `contains` parent.
        nodes = []
        for name, kind, start, end, at in decls:
            parent = None
            for p in nodes:
                if p["start"] <= start and end <= p["end"] and p["start"] != start:
                    parent = p  # sorted by start: the last one that holds it is the innermost
            qual = (parent["qual"] + "." if parent else "") + name
            nid = f"js:{rel}:{qual}"
            line = code.count("\n", 0, start) + 1
            last = code.count("\n", 0, max(start, end - 1)) + 1
            graph.add(Node(nid, qual if kind == "class" else qual + "()", "class" if kind == "class" else "function",
                           lang, rel, line, last, "", group))
            graph.link(parent["id"] if parent else fid, nid, "contains")
            nodes.append({"id": nid, "qual": qual, "start": start, "end": end, "at": at})
            by_name.setdefault(name, []).append(nid)
        parsed.append((rel, fid, code, nodes, strings))

    def owner(nodes, fid, pos):
        best = None
        for d in nodes:
            if d["start"] <= pos < d["end"] and (best is None or d["start"] >= best["start"]):
                best = d
        return best["id"] if best else fid

    edges = len(graph.edges)
    for rel, fid, code, nodes, strings in parsed:
        names_at = {d["at"] for d in nodes}
        for m in CALL.finditer(code):
            name = m.group(1)
            if m.start(1) in names_at or name in KEYWORDS or name not in by_name:
                continue
            cands = by_name[name]
            local = [c for c in cands if c.startswith(f"js:{rel}:")]
            pick = local if local else cands
            if len(pick) == 1:
                graph.link(owner(nodes, fid, m.start()), pick[0], "calls", "name")
        for value, pos in strings:
            graph.refs.setdefault(owner(nodes, fid, pos), set()).add(value)
    log(f"  javascript: {len(paths)} files, {len(graph.edges) - edges} links (by name)")
