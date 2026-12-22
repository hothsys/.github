"""CODEOWNERS syntax, coverage and owner-only paths. No network."""

import fnmatch
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
OWNER = "@hgosalia"
AGENTS = {"@VetchTheSpy", "@mindfazer"}


def entries():
    parsed = []
    for raw in (ROOT / ".github/CODEOWNERS").read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        pattern, owners = parts[0], parts[1:]
        if not owners or any(not re.fullmatch(r"@[A-Za-z0-9-]+", owner) for owner in owners):
            raise AssertionError(f"bad CODEOWNERS line: {raw!r}")
        if len(set(owners)) != len(owners):
            raise AssertionError(f"duplicate owner in CODEOWNERS line: {raw!r}")
        parsed.append((pattern, owners))
    return parsed


def matches(pattern, path):
    if pattern == "*":
        return True
    pattern = pattern.lstrip("/")
    if pattern.endswith("/**"):
        return path == pattern[:-3] or path.startswith(pattern[:-2])
    return fnmatch.fnmatchcase(path, pattern)


def owners_for(path, parsed):
    owners = None
    for pattern, line_owners in parsed:
        if matches(pattern, path):
            owners = line_owners
    return owners


class CodeownersTests(unittest.TestCase):
    def setUp(self):
        self.parsed = entries()

    def test_catch_all_is_first(self):
        self.assertEqual(self.parsed[0], ("*", [OWNER]))

    def test_every_file_is_owned(self):
        for path in ROOT.rglob("*"):
            if ".git" in path.parts or "__pycache__" in path.parts or not path.is_file():
                continue
            rel = path.relative_to(ROOT).as_posix()
            self.assertTrue(owners_for(rel, self.parsed), f"no code owner for {rel}")

    def test_sensitive_and_previously_unowned_paths_are_owner_only(self):
        for path in (
            ".github/workflows/chief-gate.yml",
            ".github/scripts/chief/gate.py",
            ".github/CODEOWNERS",
            "worker/worker.js",
            "scripts/render-dependabot.py",
            "bin/shellcheck.py",
            "configs/ruff.toml",
            "AGENTS.md",
            "DEVELOPMENT.md",
            "docs/logging.md",
            "profile/README.md",
            "CONTRIBUTING.md",
            ".gitignore",
        ):
            self.assertEqual(owners_for(path, self.parsed), [OWNER], path)

    def test_tests_keep_agent_code_owners(self):
        self.assertEqual(
            set(owners_for("tests/test_codeowners.py", self.parsed)), {OWNER} | AGENTS
        )


if __name__ == "__main__":
    unittest.main()
