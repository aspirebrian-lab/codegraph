"""The plugin is all a user installs: its bin/codegraph runs, every skill is well formed."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class Launcher(unittest.TestCase):
    @unittest.skipUnless(shutil.which("sh"), "no sh on this machine")
    def test_bin_codegraph_runs_from_any_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ)
            env.pop("PYTHONPATH", None)
            out = subprocess.run(["sh", str(ROOT / "bin" / "codegraph"), "--version"], cwd=tmp, env=env,
                                 capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertRegex(out.stdout, r"^codegraph \d+\.\d+\.\d+")

    def test_bin_codegraph_is_executable_with_lf_line_ends(self):
        data = (ROOT / "bin" / "codegraph").read_bytes()
        self.assertTrue(data.startswith(b"#!/bin/sh\n"))
        self.assertNotIn(b"\r\n", data)
        mode = subprocess.run(["git", "ls-files", "-s", "bin/codegraph"], cwd=ROOT, capture_output=True, text=True).stdout
        if mode:  # in a git checkout: the mode git will give every user
            self.assertTrue(mode.startswith("100755"), mode)


class Skills(unittest.TestCase):
    def test_every_skill_has_a_name_and_description(self):
        names = []
        for skill in sorted((ROOT / "skills").glob("*/SKILL.md")):
            head = skill.read_text(encoding="utf-8").split("---")[1]
            name = re.search(r"^name: (.+)$", head, re.M).group(1).strip()
            self.assertEqual(name, skill.parent.name)
            self.assertRegex(head, r"(?m)^description: .{40,}")
            names.append(name)
        self.assertEqual(names, ["codegraph", "open", "prime", "setup"])

    def test_plugin_and_marketplace_name_the_same_plugin(self):
        plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        self.assertEqual([p["name"] for p in market["plugins"]], [plugin["name"]])
        for cmd in ("/codegraph:setup", "/codegraph:open", "/codegraph:prime"):
            self.assertIn(cmd, plugin["description"] + (ROOT / "README.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
