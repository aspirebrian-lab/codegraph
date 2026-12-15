"""A small, generic Language Server Protocol client over stdio.

Any language with a language server that answers `textDocument/definition`
can feed the graph this way: ask "where is this defined?" for each name in
a body, and link the body to the answer.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
from pathlib import Path


def path_of(uri: str) -> str:
    """The local path of a file:// URI, also on Windows (file:///C:/x -> C:\\x)."""
    from urllib.parse import urlparse
    from urllib.request import url2pathname

    return url2pathname(urlparse(uri).path)


class Client:
    def __init__(self, command: list, root: str, timeout: float = 10.0):
        self.proc = subprocess.Popen(command, cwd=root, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.next_id = 0
        self.timeout = timeout
        self.root = Path(root).resolve()
        self.request("initialize", {"processId": os.getpid(), "rootUri": self.root.as_uri(),
                                    "capabilities": {}})
        self.notify("initialized", {})

    def _send(self, message: dict) -> None:
        body = json.dumps(message).encode()
        self.proc.stdin.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
        self.proc.stdin.flush()

    def _read(self) -> dict:
        length = 0
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise EOFError("language server stopped")
            line = line.strip()
            if not line:
                break
            if line.lower().startswith(b"content-length:"):
                length = int(line.split(b":")[1])
        return json.loads(self.proc.stdout.read(length))

    def notify(self, method: str, params: dict) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def request(self, method: str, params: dict):
        self.next_id += 1
        wanted = self.next_id
        self._send({"jsonrpc": "2.0", "id": wanted, "method": method, "params": params})
        result = {}
        done = threading.Event()

        def wait():
            try:
                while True:
                    msg = self._read()
                    if msg.get("id") == wanted and "method" not in msg:
                        result["value"] = msg.get("result")
                        break
            except (EOFError, ValueError):
                pass
            done.set()

        t = threading.Thread(target=wait, daemon=True)
        t.start()
        if not done.wait(self.timeout):
            raise TimeoutError(f"{method} took longer than {self.timeout}s")
        return result.get("value")

    def open(self, path: Path, language: str, text: str) -> str:
        uri = path.resolve().as_uri()
        self.notify("textDocument/didOpen", {"textDocument": {
            "uri": uri, "languageId": language, "version": 1, "text": text}})
        return uri

    def definition(self, uri: str, line: int, character: int):
        """(path, line) of the definition, 0-based line, or None."""
        found = self.request("textDocument/definition", {
            "textDocument": {"uri": uri}, "position": {"line": line, "character": character}})
        if isinstance(found, list):
            found = found[0] if found else None
        if not found:
            return None
        target = found.get("uri") or found.get("targetUri")
        rng = found.get("range") or found.get("targetSelectionRange") or {}
        if not target or not target.startswith("file://"):
            return None
        return path_of(target), rng.get("start", {}).get("line", 0)

    def close(self) -> None:
        try:
            self.request("shutdown", {})
            self.notify("exit", {})
        except Exception:
            pass
        self.proc.kill()
