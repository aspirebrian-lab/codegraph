"""Which code is a ticket about? Scores every function, type and file against its words.

A word counts more the fewer symbols have it (BM25), so "file" or "add" hardly matter and
"watcher" does. The words of a symbol are its name, its path, its doc line and its code, with
names cut into parts: `refresh_command` has "refresh" and "command". A file counts with its
whole text only when no symbol in it does that already (a README, a config file).

Following the links of the graph to the neighbours of a good match did not find more
(bench/prime.py), so it is not done."""
from __future__ import annotations

import math
import re
from collections import Counter
from pathlib import Path

TEST = re.compile(r"(^|/)(tests?|__tests__|specs?|fixtures|benches)/|(^|/)test_[^/]*$|[._-](test|tests|spec)\.[^/]*$|Tests?\.cs$")
KINDS_OUT = ("module", "field", "const")
K1, B = 1.2, 0.6
NAME, PATH, DOC, TITLE, EXACT = 4, 2, 2, 2, 12
_PART = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")


def stem(word: str) -> str:
    """Enough to let "commits", "committed" and "committing" meet."""
    for end in ("ing", "ed", "es", "s"):
        if word.endswith(end) and len(word) - len(end) >= 3 and not word.endswith("ss"):
            word = word[: -len(end)]
            if end in ("ing", "ed") and len(word) > 3 and word[-1] == word[-2] and word[-1] not in "sl":
                word = word[:-1]
            break
    return word[:-1] if word.endswith("e") and len(word) > 3 else word


def parts(text: str) -> list:
    return [stem(p.lower()) for p in _PART.findall(text) if len(p) > 1]


def rank(graph, code: Path, title: str, text: str, stop=()) -> list:
    """[(score, node, words that led to it)], best first. `code` is a checkout of the graph's commit."""
    nodes = [n for n in graph.nodes.values() if n.kind not in KINDS_OUT and not TEST.search(n.file)]
    lines, terms = {}, {}
    stopped = {stem(w) for w in stop}
    split = {n.file for n in nodes if n.line}
    for n in nodes:
        if n.file not in lines:
            try:
                lines[n.file] = (Path(code) / n.file).read_text(encoding="utf-8", errors="replace").split("\n")
            except OSError:
                lines[n.file] = []
        words = Counter()
        for weight, said in ((NAME, n.name if n.kind != "file" else ""), (PATH, n.file), (DOC, n.doc or "")):
            for w in parts(said):
                words[w] += weight
        if n.line or n.file not in split:
            for w in parts("\n".join(lines[n.file][n.line - 1: n.end] if n.line else lines[n.file])):
                words[w] += 1
        terms[n.id] = words
    if not nodes:
        return []
    have = Counter(w for words in terms.values() for w in words)
    size = {i: sum(words.values()) for i, words in terms.items()}
    mean = sum(size.values()) / len(size) or 1
    asked = Counter()
    for weight, said in ((TITLE, title), (1, text)):
        for w in parts(said):
            if w not in stopped:
                asked[w] += weight

    score, why = {}, {}
    for n in nodes:
        words, got = terms[n.id], {}
        for w, times in asked.items():
            if w in words:
                rare = math.log(1 + (len(nodes) - have[w] + 0.5) / (have[w] + 0.5))
                tf = words[w] * (K1 + 1) / (words[w] + K1 * (1 - B + B * size[n.id] / mean))
                got[w] = rare * tf * min(1 + math.log(times), 3)
        score[n.id] = sum(got.values())
        why[n.id] = sorted(got, key=lambda w: (-got[w], w))[:3]

    # A name the ticket writes as code: `price()`, `Graph.load`, app/core.py
    named = {m.strip("`").rstrip("()") for m in re.findall(r"`[^`\s]+`|[\w.]+\(\)|[\w./-]+\.\w{1,4}\b", title + "\n" + text)}
    for n in nodes:
        bare = n.name.rstrip("()")
        if (n.kind == "file" and any(n.file == m or n.file.endswith("/" + m) for m in named)) or \
                (n.kind != "file" and (bare in named or bare.rsplit(".", 1)[-1] in named)):
            score[n.id] += EXACT

    return sorted(((s, graph.nodes[i], why[i]) for i, s in score.items() if s > 0), key=lambda x: (-x[0], x[1].id))
