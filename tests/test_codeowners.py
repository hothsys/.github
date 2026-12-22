"""CODEOWNERS syntax and ownership scope. No network."""

import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
OWNER = "@hgosalia"
SHARED = {OWNER, "@VetchTheSpy", "@mindfazer"}

OWNER_ONLY_PREFIXES = (".github/", "worker/", "configs/", "scripts/", "bin/")
OWNER_ONLY_FILES = {"AGENTS.md", "ruff.toml"}
SHARED_PREFIXES = ("docs/", "profile/", "tests/")
SHARED_FILES = {"CONTRIBUTING.md", "DEVELOPMENT.md"}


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


def expected_owners(path):
    if path in OWNER_ONLY_FILES or path.startswith(OWNER_ONLY_PREFIXES):
        return [OWNER]
    if path in SHARED_FILES or path.startswith(SHARED_PREFIXES):
        return SHARED
    return None


class CodeownersTests(unittest.TestCase):
    def setUp(self):
        self.parsed = entries()

    def test_no_catch_all(self):
        self.assertNotIn("*", [pattern for pattern, _ in self.parsed])

    def test_every_file_matches_the_scope(self):
        # Exhaustive, not sampled: sensitive shared automation is
        # owner-only, docs and tests are shared, and anything else in
        # the repo (for example .gitignore) stays unowned.
        for path in ROOT.rglob("*"):
            if ".git" in path.parts or "__pycache__" in path.parts or not path.is_file():
                continue
            rel = path.relative_to(ROOT).as_posix()
            owners = owners_for(rel, self.parsed)
            expected = expected_owners(rel)
            if expected is None:
                self.assertIsNone(owners, rel)
            elif isinstance(expected, set):
                self.assertEqual(set(owners), expected, rel)
            else:
                self.assertEqual(owners, expected, rel)

    def test_sensitive_shared_automation_is_owner_only(self):
        for path in (
            ".github/workflows/chief-gate.yml",
            ".github/scripts/chief/gate.py",
            ".github/CODEOWNERS",
            "worker/worker.js",
            "worker/wrangler.toml",
            "scripts/render-dependabot.py",
            "bin/shellcheck.py",
            "configs/ruff.toml",
            "configs/biome.json",
            "AGENTS.md",
            "ruff.toml",
        ):
            self.assertEqual(owners_for(path, self.parsed), [OWNER], path)

    def test_docs_and_tests_are_shared(self):
        for path in (
            "docs/logging.md",
            "docs/README-template.md",
            "profile/README.md",
            "CONTRIBUTING.md",
            "DEVELOPMENT.md",
            "tests/test_codeowners.py",
            "tests/screenshots/capture-core.test.js",
        ):
            self.assertEqual(set(owners_for(path, self.parsed)), SHARED, path)

    def test_root_dependency_manifests_and_lockfiles_are_unowned(self):
        # Unowned, so Dependabot merges stay eligible without
        # owner-only code ownership on these paths.
        for path in (
            "package.json",
            "package-lock.json",
            "yarn.lock",
            "pnpm-lock.yaml",
            "Gemfile",
            "Gemfile.lock",
            "pyproject.toml",
            "uv.lock",
            "requirements.txt",
            "Cargo.toml",
            "Cargo.lock",
            "go.mod",
            "go.sum",
        ):
            self.assertIsNone(owners_for(path, self.parsed), path)

    def test_root_patterns_do_not_claim_nested_files(self):
        # docs/AGENTS.md is a doc, so it is shared, and is not claimed
        # by the root /AGENTS.md owner-only line.
        self.assertFalse(matches("/AGENTS.md", "docs/AGENTS.md"))
        self.assertEqual(set(owners_for("docs/AGENTS.md", self.parsed)), SHARED)


if __name__ == "__main__":
    unittest.main()
