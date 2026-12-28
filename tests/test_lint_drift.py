"""Lint config drift report (#784): differences are named, allowed overrides are not."""

import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "check-lint-drift.py"


class LintDrift(unittest.TestCase):
    def check(self, files):
        with tempfile.TemporaryDirectory() as tmp:
            for name, text in files.items():
                (pathlib.Path(tmp) / name).write_text(text)
            result = subprocess.run(
                [sys.executable, str(SCRIPT), str(ROOT / "configs"), tmp],
                capture_output=True,
                text=True,
            )
        return result.returncode, result.stdout

    def org(self, name):
        return (ROOT / "configs" / name).read_text()

    def test_allowed_override_is_not_drift(self):
        ruff = self.org("ruff.toml").replace('"py311"', '"py37"')
        ruff = ruff.replace("[format]", '[lint.per-file-ignores]\n"a.py" = ["B023"]\n\n[format]')
        self.assertEqual(self.check({"ruff.toml": ruff, "a.py": ""}), (0, ""))

    def test_changed_setting_is_named(self):
        ruff = self.org("ruff.toml").replace("line-length = 100", "line-length = 120")
        self.assertEqual(self.check({"ruff.toml": ruff}), (1, "ruff.toml: line-length differs\n"))

    def test_missing_config_only_where_there_is_code(self):
        self.assertEqual(self.check({"app.js": ""}), (1, "biome.json: missing\n"))
        self.assertEqual(self.check({"README.md": ""}), (0, ""))


if __name__ == "__main__":
    unittest.main()
