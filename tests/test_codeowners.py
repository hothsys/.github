"""CODEOWNERS syntax, coverage and owner-only paths. No network."""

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
    # A single * or ? stays within one path segment, as on GitHub, so a
    # root file pattern cannot claim a nested file of the same name.
    regex = ""
    for char in pattern:
        if char == "*":
            regex += "[^/]*"
        elif char == "?":
            regex += "[^/]"
        else:
            regex += re.escape(char)
    return re.fullmatch(regex, path) is not None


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
            owners = owners_for(rel, self.parsed)
            self.assertTrue(owners, f"no code owner for {rel}")
            if rel.startswith("tests/"):
                self.assertEqual(set(owners), {OWNER} | AGENTS, rel)
            else:
                # Exhaustive, not sampled: no agent code ownership outside
                # tests, so an agent approval alone cannot satisfy the
                # code-owner rule on any other path in this repo.
                self.assertEqual(owners, [OWNER], rel)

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
        self.assertEqual(
            set(owners_for("tests/screenshots/capture-core.test.js", self.parsed)),
            {OWNER} | AGENTS,
        )

    def test_root_patterns_do_not_claim_nested_files(self):
        # docs/AGENTS.md falls to the catch-all, still owner-only, and is
        # not claimed by the root /AGENTS.md line.
        self.assertFalse(matches("/AGENTS.md", "docs/AGENTS.md"))
        self.assertEqual(owners_for("docs/AGENTS.md", self.parsed), [OWNER])


if __name__ == "__main__":
    unittest.main()
