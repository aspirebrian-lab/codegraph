import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from codegraph import repos


class RepoList(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.file = Path(self.tmp.name) / "config" / "repos.json"
        env = mock.patch.dict(os.environ, {"CODEGRAPH_CONFIG": str(self.file)})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self.tmp.cleanup)
        self.one = str(Path(self.tmp.name) / "one")
        self.two = str(Path(self.tmp.name) / "two")

    def test_old_format_is_read(self):
        self.file.parent.mkdir(parents=True)
        self.file.write_text(json.dumps({"ASP": self.one, "web": self.one, "OPS": self.two}), encoding="utf-8")
        listed = {r["name"]: r for r in repos.load()}
        self.assertEqual(listed["one"]["keys"], ["ASP", "WEB"])
        self.assertEqual(repos.by_key("asp"), self.one)
        self.assertEqual(repos.by_key("OPS"), self.two)

    def test_add_writes_the_new_format(self):
        self.file.parent.mkdir(parents=True)
        self.file.write_text(json.dumps({"ASP": self.one}), encoding="utf-8")
        repos.add(self.two, keys=["ops"])
        data = json.loads(self.file.read_text(encoding="utf-8"))
        self.assertEqual([r["name"] for r in data["repos"]], ["one", "two"])
        self.assertEqual(data["repos"][1]["keys"], ["OPS"])

    def test_add_twice_merges(self):
        repos.add(self.one, keys=["ASP"])
        repos.add(self.one, keys=["ASP", "WEB"], projects=["Web"])
        (only,) = repos.load()
        self.assertEqual((only["keys"], only["projects"]), (["ASP", "WEB"], ["Web"]))

    def test_names(self):
        repos.add(self.one, name="Shop")
        self.assertEqual(repos.named("shop")["path"], self.one)
        with self.assertRaises(ValueError):
            repos.add(self.two, name="shop")
        repos.remove("SHOP")
        self.assertEqual(repos.load(), [])
        with self.assertRaises(ValueError):
            repos.remove("shop")

    def test_shared_key_needs_the_project(self):
        repos.add(self.one, keys=["ASP"], projects=["Marteko language"])
        repos.add(self.two, keys=["ASP"], projects=["CodeGraph"])
        self.assertEqual(repos.by_key("ASP", "codegraph"), self.two)
        self.assertEqual(repos.by_key("ASP", "Marteko language"), self.one)
        with self.assertRaises(ValueError) as said:
            repos.by_key("ASP")
        self.assertIn("--project", str(said.exception))

    def test_repo_without_projects_takes_the_rest(self):
        repos.add(self.one, keys=["ASP"])
        repos.add(self.two, keys=["ASP"], projects=["CodeGraph"])
        self.assertEqual(repos.by_key("ASP", "CodeGraph"), self.two)
        self.assertEqual(repos.by_key("ASP", "Website"), self.one)
        self.assertEqual(repos.by_key("ASP"), self.one)

    def test_unknown_key(self):
        with self.assertRaises(ValueError):
            repos.by_key("NOPE")


if __name__ == "__main__":
    unittest.main()
