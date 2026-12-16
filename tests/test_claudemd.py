import contextlib
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from codegraph import claudemd
from codegraph.claudemd import START, END, apply, block, plan


def run_cli(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        claudemd.main(list(argv))
    return out.getvalue()


class Block(unittest.TestCase):
    def test_repo_auto(self):
        self.assertIn("leave `.codegraph/` out of the PR", block("repo", "auto", "app", "ASP"))
        b = block("repo", "auto", "app", "ASP", workflow=False)
        self.assertTrue(b.startswith(START) and b.endswith(END))
        self.assertLessEqual(len(b.splitlines()), 15)
        self.assertIn("codegraph export --base HEAD", b)
        self.assertIn("/codegraph:prime ASP-123", b)
        self.assertNotIn("codegraph refresh", b)
        self.assertIn("only when the user asks", b)
        self.assertNotIn("--body", b)  # it does not tell Claude how to read code

    def test_local_manual(self):
        b = block("local", "manual", "app")
        self.assertIn("codegraph refresh app", b)
        self.assertNotIn("export --base", b)
        self.assertIn("Scan now", b)
        self.assertIn("codegraph impact", b)
        self.assertIn("codegraph branch", b)

    def test_manual_line_only_for_manual(self):
        self.assertNotIn("Scan now", block("local", "auto", "app"))
        self.assertIn("Scan now", block("repo", "manual", "app"))

    def test_bad_values(self):
        with self.assertRaises(ValueError):
            block("cloud", "auto", "app")


class Apply(unittest.TestCase):
    def setUp(self):
        self.old = block("repo", "auto", "app")
        self.new = block("local", "manual", "app")

    def test_appended_with_blank_line(self):
        out = apply("# App\n\nNotes.\n", self.old)
        self.assertEqual(out, "# App\n\nNotes.\n\n" + self.old + "\n")

    def test_no_trailing_newline_and_empty(self):
        self.assertEqual(apply("# App", self.old), "# App\n\n" + self.old + "\n")
        self.assertEqual(apply("", self.old), self.old + "\n")

    def test_replace_in_place_keeps_rest(self):
        text = "# Top\n\n  odd \t spaces\n\n" + self.old + "\n\nAfter  \n\n\n"
        out = apply(text, self.new)
        self.assertEqual(out, text.replace(self.old, self.new))
        self.assertTrue(out.startswith("# Top\n\n  odd \t spaces\n\n"))
        self.assertTrue(out.endswith("\n\nAfter  \n\n\n"))

    def test_idempotent(self):
        once = apply("# App\n", self.old)
        self.assertEqual(apply(once, self.old), once)
        self.assertEqual(apply(apply(once, self.new), self.new), apply(once, self.new))

    def test_crlf_kept(self):
        text = "# App\r\n\r\nNotes.\r\n"
        out = apply(text, self.old)
        self.assertNotIn("\n", out.replace("\r\n", ""))
        swapped = apply(out, self.new)
        self.assertNotIn("\n", swapped.replace("\r\n", ""))
        self.assertTrue(swapped.startswith("# App\r\n\r\nNotes.\r\n\r\n" + START))
        self.assertEqual(apply(out, self.old), out)


class Plan(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "CLAUDE.md"
        self.b = block("repo", "auto", "app")

    def test_missing_file(self):
        diff, text = plan(self.path, self.b)
        self.assertIn("+" + START, diff)
        self.assertEqual(text, self.b + "\n")
        self.assertFalse(self.path.exists())

    def test_no_change_gives_empty_diff(self):
        self.path.write_bytes(apply("# A\n", self.b).encode("utf-8"))
        self.assertEqual(plan(self.path, self.b)[0], "")

    def test_crlf_file_stays_crlf(self):
        self.path.write_bytes(b"# A\r\n\r\ntext\r\n")
        _, text = plan(self.path, self.b)
        self.assertNotIn("\n", text.replace("\r\n", ""))


class Cli(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "app"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=self.repo, check=True)
        self.claude = self.repo / "CLAUDE.md"
        self.claude.write_text("# App\n", encoding="utf-8")
        env = mock.patch.dict(os.environ, {"CODEGRAPH_CONFIG": str(Path(tmp.name) / "repos.json")})
        env.start()
        self.addCleanup(env.stop)

    def test_prints_diff_and_writes_nothing(self):
        out = run_cli(str(self.repo), "--storage", "local", "--scan", "auto")
        self.assertIn("+" + START, out)
        self.assertIn("codegraph refresh", out)
        self.assertEqual(self.claude.read_text(encoding="utf-8"), "# App\n")

    def test_write(self):
        run_cli(str(self.repo), "--storage", "repo", "--scan", "auto", "--write")
        text = self.claude.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# App\n\n" + START))
        self.assertIn("export --base HEAD", text)
        self.assertIn("already current", run_cli(str(self.repo), "--storage", "repo", "--scan", "auto"))

    def test_defaults(self):
        self.assertIn("codegraph refresh", run_cli(str(self.repo)))  # no .codegraph/: local
        self.assertIn("Scan now", run_cli(str(self.repo)))  # scan manual
        (self.repo / ".codegraph").mkdir()
        (self.repo / ".codegraph" / "meta.json").write_text('{"format": 1}', encoding="utf-8")  # an export
        self.assertIn("export --base HEAD", run_cli(str(self.repo)))

    def test_entry_fields_win(self):
        from codegraph import repos
        repos.save([{"name": "app", "path": str(self.repo), "keys": ["ASP"], "storage": "local", "scan": "auto"}])
        (self.repo / ".codegraph").mkdir()
        out = run_cli("app")
        self.assertIn("codegraph refresh app", out)
        self.assertNotIn("Scan now", out)
        self.assertIn("ASP-123", out)


if __name__ == "__main__":
    unittest.main()
