"""Which branch is the base: a local main that was never pulled must not hide merged work."""
import subprocess
import tempfile
import unittest
from pathlib import Path

from codegraph.__main__ import default_base

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]


def git(cwd, *args):
    return subprocess.run([*GIT, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class DefaultBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.origin, self.mine, self.other = base / "origin.git", base / "mine", base / "other"
        git(base, "init", "-q", "--bare", "-b", "main", str(self.origin))
        git(base, "clone", "-q", str(self.origin), str(self.other))
        (self.other / "a.py").write_text("A = 1\n", encoding="utf-8")
        git(self.other, "add", "-A")
        git(self.other, "commit", "-q", "-m", "first")
        git(self.other, "push", "-q", "origin", "HEAD:main")
        git(base, "clone", "-q", str(self.origin), str(self.mine))

    def tearDown(self):
        self.tmp.cleanup()

    def merge_elsewhere(self):
        """Someone merges a PR on GitHub; this clone only fetches."""
        (self.other / "b.py").write_text("B = 2\n", encoding="utf-8")
        git(self.other, "add", "-A")
        git(self.other, "commit", "-q", "-m", "merged PR")
        git(self.other, "push", "-q", "origin", "HEAD:main")
        git(self.mine, "fetch", "-q")

    def test_current_main(self):
        self.assertEqual(default_base(self.mine), "main")

    def test_main_behind_origin(self):
        self.merge_elsewhere()
        self.assertEqual(default_base(self.mine), "origin/main")

    def test_main_with_own_commits_stays(self):
        self.merge_elsewhere()
        (self.mine / "c.py").write_text("C = 3\n", encoding="utf-8")
        git(self.mine, "add", "-A")
        git(self.mine, "commit", "-q", "-m", "local work")
        self.assertEqual(default_base(self.mine), "main")


if __name__ == "__main__":
    unittest.main()
