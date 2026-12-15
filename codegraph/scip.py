"""Minimal reader for SCIP index files (protobuf), without dependencies.

Only the fields codegraph needs: documents, occurrences and symbol information.
Schema: https://github.com/sourcegraph/scip/blob/main/scip.proto
"""
from __future__ import annotations


def _varint(buf: bytes, i: int):
    shift = result = 0
    while True:
        b = buf[i]
        i += 1
        result |= (b & 0x7F) << shift
        if b < 0x80:
            return result, i
        shift += 7


def _fields(buf: bytes):
    """Yield (field number, wire type, value) for one message."""
    i, n = 0, len(buf)
    while i < n:
        key, i = _varint(buf, i)
        field, wire = key >> 3, key & 7
        if wire == 0:
            value, i = _varint(buf, i)
        elif wire == 2:
            size, i = _varint(buf, i)
            value = buf[i:i + size]
            i += size
        elif wire == 1:
            value = buf[i:i + 8]
            i += 8
        elif wire == 5:
            value = buf[i:i + 4]
            i += 4
        else:
            raise ValueError(f"unsupported wire type {wire}")
        yield field, wire, value


def _ints(value, wire):
    if wire == 0:
        return [value]
    out, i = [], 0
    while i < len(value):
        v, i = _varint(value, i)
        out.append(v)
    return out


def _occurrence(buf: bytes) -> dict:
    occ = {"range": [], "symbol": "", "roles": 0, "enclosing": []}
    for f, w, v in _fields(buf):
        if f == 1:
            occ["range"] += _ints(v, w)
        elif f == 2:
            occ["symbol"] = v.decode("utf-8", "replace")
        elif f == 3:
            occ["roles"] = v
        elif f == 7:
            occ["enclosing"] += _ints(v, w)
    return occ


def _symbol_info(buf: bytes) -> dict:
    info = {"symbol": "", "kind": 0, "display_name": "", "enclosing_symbol": "", "doc": "", "implements": []}
    for f, w, v in _fields(buf):
        if f == 1:
            info["symbol"] = v.decode("utf-8", "replace")
        elif f == 3 and not info["doc"]:
            info["doc"] = v.decode("utf-8", "replace")
        elif f == 4:  # a relationship: {1: symbol, 3: is_implementation}
            rel = {a: b for a, _, b in _fields(v)}
            if rel.get(3):
                info["implements"].append(rel.get(1, b"").decode("utf-8", "replace"))
        elif f == 5:
            info["kind"] = v
        elif f == 6:
            info["display_name"] = v.decode("utf-8", "replace")
        elif f == 8:
            info["enclosing_symbol"] = v.decode("utf-8", "replace")
    return info


def read(path: str) -> list[dict]:
    """Return the documents of a SCIP index: path, language, occurrences, symbols."""
    with open(path, "rb") as fh:
        data = fh.read()
    docs = []
    for f, _, v in _fields(data):
        if f != 2:
            continue
        doc = {"path": "", "language": "", "occurrences": [], "symbols": []}
        for df, _, dv in _fields(v):
            if df == 1:
                doc["path"] = dv.decode("utf-8", "replace")
            elif df == 2:
                doc["occurrences"].append(_occurrence(dv))
            elif df == 3:
                doc["symbols"].append(_symbol_info(dv))
            elif df == 4:
                doc["language"] = dv.decode("utf-8", "replace")
        docs.append(doc)
    return docs
