"""The benchmark of `codegraph prime` (bench/prime.py): does it name the code a ticket changed?"""
import contextlib
import io
import json
import os
import sys
import unittest
from pathlib import Path

from tests.test_storage import Base, GIT
import subprocess

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bench"))
import prime as bench  # noqa: E402

CORE = "def price(n):\n    return n * 2\n\n\ndef total(items):\n    return sum(price(i) for i in items)\n"


class Bench(Base):
    def git(self, *args):
        return subprocess.run([*GIT, *args], cwd=self.repo, check=True, capture_output=True, text=True).stdout.strip()

    def write(self, name, text):
        path = self.repo / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def setUp(self):
        super().setUp()
        self.write("app/core.py", CORE)
        self.write("app/mail.py", "def send(to):\n    return to\n")
        self.write("tests/test_core.py", "def test_price():\n    assert True\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "more")
        self.git("checkout", "-q", "-b", "feat")
        self.write("app/core.py", CORE.replace("n * 2", "n * 3"))
        self.write("app/new.py", "def brand_new():\n    return 1\n")
        self.write("tests/test_core.py", "def test_price():\n    assert 1\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "feat")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "-m", "merge", "feat")
        self.merge = self.git("rev-parse", "HEAD")

    def case(self, text):
        return {"ticket": "SHP-1", "merge": self.merge, "title": "A ticket", "text": text}

    def test_finds_what_the_ticket_changed(self):
        (r,) = bench.measure(self.repo, [self.case("Change `price()` to triple.")])
        self.assertEqual(r["truth"], ["app/core.py price()"])  # not the new file, not the test
        self.assertEqual((r["found"], r["files_found"], r["files"]), (["app/core.py price()"], 1, 1))
        self.assertGreater(r["tokens"], 0)

    def test_a_neighbour_is_near_not_found(self):
        (r,) = bench.measure(self.repo, [self.case("Change `total()`.")])
        self.assertEqual((r["found"], r["near"]), ([], ["app/core.py price()"]))

    def test_a_miss_is_a_miss(self):
        (r,) = bench.measure(self.repo, [self.case("Change `send()`.")])
        self.assertEqual((r["found"], r["files_found"], r["picked"]), ([], 0, 1))

    def test_the_repository_is_left_as_it_was(self):
        before = (self.git("status", "--porcelain"), self.git("worktree", "list"), self.git("branch", "-a"))
        bench.measure(self.repo, [self.case("x")])
        self.assertEqual(before, (self.git("status", "--porcelain"), self.git("worktree", "list"), self.git("branch", "-a")))

    def run_main(self, *extra):
        cases = self.base / "cases.json"
        cases.write_text(json.dumps([self.case("Change `price()`.")]), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = bench.main(["--repo", str(self.repo), "--cases", str(cases), *extra])
        return code, out.getvalue()

    def test_same_numbers_every_time(self):
        root = Path(bench.__file__).resolve().parent.parent
        cases = self.base / "cases.json"
        cases.write_text(json.dumps([self.case("Change `price()` and `total()`.")]), encoding="utf-8")
        said = {subprocess.run([sys.executable, str(root / "bench" / "prime.py"), "-v", "--repo", str(self.repo),
                                "--cases", str(cases)], env=dict(os.environ, PYTHONHASHSEED=seed), check=True,
                               capture_output=True, text=True).stdout for seed in "0123"}
        self.assertEqual(len(said), 1)

    def test_command_and_limit(self):
        code, said = self.run_main("--min", "100")
        self.assertEqual(code, 0)
        self.assertIn("SHP-1", said)
        self.assertIn("100%", said)
        self.assertEqual(self.run_main("--min", "101")[0], 1)


if __name__ == "__main__":
    unittest.main()
