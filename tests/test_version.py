import json
import re
import unittest
from pathlib import Path

import codegraph

ROOT = Path(__file__).resolve().parent.parent


class OneVersion(unittest.TestCase):
    def test_package_plugin_and_pyproject_agree(self):
        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        project = re.search(r'^version = "([^"]+)"', pyproject, re.M).group(1)
        self.assertEqual({codegraph.__version__, project, plugin["version"]}, {codegraph.__version__})


if __name__ == "__main__":
    unittest.main()
