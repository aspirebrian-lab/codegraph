"""The start page server: cards, graph pages, indexing from the page, and its guards."""
import argparse
import http.client
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from codegraph import repos, server

GIT = ["git", "-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false"]


class StartPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name)
        repo = base / "shop"
        (repo / "app").mkdir(parents=True)
        (repo / "app" / "core.py").write_text("def price(n):\n    return n * 2\n", encoding="utf-8")
        for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "base"]):
            subprocess.run([*GIT, *args], cwd=repo, check=True, capture_output=True)
        cls.env = mock.patch.dict(os.environ, {"CODEGRAPH_CONFIG": str(base / "repos.json"),
                                               "CODEGRAPH_CACHE": str(base / "cache"),
                                               "CODEGRAPH_HOME": str(base / "home")})
        cls.env.start()
        repos.add(str(repo.resolve()), keys=["SHP"])
        args = argparse.Namespace(base=None, depth=2, refresh=False, no_lsp=True)
        started, failed = threading.Event(), []

        def ready(srv, url):
            cls.srv, cls.port = srv, srv.server_address[1]
            started.set()

        def run():
            try:  # `here` is no repository: only the registered one is listed
                server.start(None, args, open_browser=False, ready=ready, here=str(base))
            except BaseException as err:  # noqa: BLE001
                failed.append(err)
                started.set()

        threading.Thread(target=run, daemon=True).start()
        if not started.wait(120) or failed:
            cls.env.stop()
            raise RuntimeError(f"the server did not start: {failed}")

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.env.stop()
        cls.tmp.cleanup()

    def ask(self, method, path, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request(method, path, headers=headers or {})
        r = conn.getresponse()
        body = r.read()
        conn.close()
        return r.status, body

    def test_only_on_localhost(self):
        self.assertEqual(self.srv.server_address[0], "127.0.0.1")
        status, _ = self.ask("GET", "/api/repos", {"Host": "evil.example:80"})
        self.assertEqual(status, 403)

    def test_post_needs_the_header(self):
        status, _ = self.ask("POST", "/api/index/shop")
        self.assertEqual(status, 403)

    def test_index_then_open_and_go_back(self):
        status, page = self.ask("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"codegraph", page)
        cards = json.loads(self.ask("GET", "/api/repos")[1])
        self.assertEqual([c["name"] for c in cards], ["shop"])
        self.assertNotIn("summary", cards[0])
        self.assertEqual((cards[0]["storage"], cards[0]["scan"]), ("local", "manual"))
        self.assertEqual(self.ask("GET", "/r/shop/")[0], 302)  # not indexed yet: back to the start

        status, _ = self.ask("POST", "/api/index/shop", {"X-Codegraph": "1"})
        self.assertEqual(status, 200)
        for _ in range(100):
            job = json.loads(self.ask("GET", "/api/job/shop")[1])
            if job["state"] != "running":
                break
            time.sleep(0.1)
        self.assertEqual(job["state"], "done", job)
        self.assertTrue(job["lines"])

        (card,) = json.loads(self.ask("GET", "/api/repos")[1])
        self.assertEqual((card["summary"]["nodes"] > 0, card["stale"]), (True, False))
        self.assertEqual(card["summary"]["languages"], ["python"])
        self.assertTrue((Path(os.environ["CODEGRAPH_HOME"]) / "shop" / "STATUS.md").exists())
        status, graph = self.ask("GET", "/r/shop/")
        self.assertEqual(status, 200)
        self.assertIn(b'id="home"', graph)
        self.assertEqual(self.ask("GET", "/r/nope/")[0], 404)

    def test_tokens_card(self):
        from codegraph import tokens
        status, body = self.ask("GET", "/api/tokens")
        self.assertEqual((status, json.loads(body)["rows"]), (200, None))  # nothing counted yet
        shop = repos.named("shop")["path"]
        for repo, given in ((tokens.repo_key(shop), 5), ("another", 20)):
            tokens._append({"day": 1, "repo": repo, "given": given, "files": {}})
        total = [json.loads(self.ask("GET", path)[1])["rows"][0]["numbers"][-1]
                 for path in ("/api/tokens", "/api/tokens/shop")]
        self.assertEqual(total, [25, 5])
        self.assertEqual(self.ask("GET", "/api/tokens/nope")[0], 404)


if __name__ == "__main__":
    unittest.main()
