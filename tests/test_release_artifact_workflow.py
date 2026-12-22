#!/usr/bin/env python3
"""Exercise the release lookup and fallback steps without API calls or publishing."""

import json
import os
import re
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github/workflows/reusable-release.yml").read_text()
SHA = "1" * 40


def step(name):
    section = WORKFLOW.split(f"      - name: {name}\n", 1)[1].split("\n      - name:", 1)[0]
    return section, textwrap.dedent(section.split("        run: |\n", 1)[1])


def listing(*rows):
    return json.dumps({"total_count": len(rows), "artifacts": rows})


def artifact(expired=False):
    return {"name": "tested macOS", "id": 234, "expired": expired}


class ReleaseLookup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        (self.work / ".release-src").symlink_to(ROOT, target_is_directory=True)
        gh = self.work / "gh"
        gh.write_text(
            """#!/usr/bin/env bash
case "$1" in
  run) printf '%s\\n' "$FIXTURE_RUNS"; exit "$FIXTURE_RUN_STATUS" ;;
  api)
    case " $* " in
      *" --method GET --paginate repos/{owner}/{repo}/actions/runs/123/artifacts -f name=tested macOS -F per_page=100 "*) ;;
      *) echo 'unexpected artifact request'; exit 2 ;;
    esac
    printf '%s\\n' "$FIXTURE_ARTIFACTS"
    exit "$FIXTURE_ARTIFACT_STATUS" ;;
  *) exit 2 ;;
esac
"""
        )
        gh.chmod(0o700)
        self.env = {
            **os.environ,
            "PATH": f"{self.work}{os.pathsep}{os.environ['PATH']}",
            "GITHUB_OUTPUT": str(self.work / "output"),
            "GITHUB_ENV": str(self.work / "environment"),
            "ARTIFACT_NAME": "tested macOS",
            "sha": SHA,
        }

    def lookup(self, payload, *, api_status=0, matches=True, run_status=0, event="push", head_branch="main"):
        runs = [{"databaseId": 123, "headSha": SHA, "event": event, "headBranch": head_branch}] if matches else []
        _, script = step("Find the tested build and its live artifact")
        return self.run_shell(
            script,
            FIXTURE_RUNS=json.dumps(runs),
            FIXTURE_RUN_STATUS=str(run_status),
            FIXTURE_ARTIFACTS=payload,
            FIXTURE_ARTIFACT_STATUS=str(api_status),
        )

    def run_shell(self, script, **variables):
        return subprocess.run(
            ["bash", "-e", "-c", script],
            env={**self.env, **variables},
            cwd=self.work,
            capture_output=True,
            text=True,
            check=False,
        )

    def outputs(self):
        return dict(line.split("=", 1) for line in (self.work / "output").read_text().splitlines())

    def fallback(self, result, command):
        self.assertEqual(result.returncode, 0, result.stderr)
        yml, script = step("Rebuild when no tested artifact exists")
        self.assertIn("if: steps.lookup.outputs.artifact_id == ''", yml)
        values = self.outputs()
        self.assertEqual(values["artifact_id"], "")
        return self.run_shell(
            script,
            BUILD_COMMAND=command,
            RUN_ID=values["run_id"],
            FALLBACK_REASON=values["fallback_reason"],
        )

    def test_exact_live_artifact_is_downloaded_at_the_existing_path(self):
        result = self.lookup(listing(artifact()))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.outputs()["artifact_id"], "234")
        download = WORKFLOW.split("      - name: Download the tested artifact\n", 1)[1].split(
            "\n      - name:", 1
        )[0]
        self.assertIn("if: steps.lookup.outputs.artifact_id != ''", download)
        self.assertIn("artifact-ids: ${{ steps.lookup.outputs.artifact_id }}", download)
        self.assertIn("path: release-asset", download)
        self.assertIn("run-id: ${{ steps.lookup.outputs.run_id }}", download)
        self.assertNotIn("continue-on-error", download)

    def test_missing_and_expired_artifacts_allow_only_the_warned_rebuild(self):
        for payload in (listing(), listing(artifact(expired=True))):
            with self.subTest(payload=payload):
                result = self.fallback(self.lookup(payload), 'printf "fixture rebuild\\n"')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("build run 123 is missing or expired", result.stdout)
                self.assertIn("this is not the CI-tested build", result.stdout)
                self.assertIn("fixture rebuild", result.stdout)
                self.assertIn("REBUILT=true", (self.work / "environment").read_text())
        self.assertIn(
            "These assets were rebuilt on the tag, not reused from a tested build run.", WORKFLOW
        )

    def test_missing_artifact_without_rebuild_command_stops_with_reason(self):
        result = self.fallback(self.lookup(listing()), "")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("build run 123 is missing or expired", result.stdout)
        self.assertIn("sets no build-command", result.stdout)
        self.assertFalse((self.work / "environment").exists())

    def test_pull_request_build_is_not_reused(self):
        # A successful pull request run for the tag commit does not count
        # (#700); the lookup reports no build, as if it were absent.
        result = self.fallback(
            self.lookup("unused", event="pull_request"), 'printf "fixture rebuild\\n"'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"no successful build run for {SHA}", result.stdout)
        self.assertIn("--event push", WORKFLOW)
        self.assertIn("--branch main", WORKFLOW)
        self.assertIn("--json databaseId,headSha,event,headBranch", WORKFLOW)

    def test_tag_push_build_is_not_reused(self):
        # A successful tag-push build for the same commit is a different
        # source from the reviewed main build (#700); only a push to
        # main supplies the published artifact.
        result = self.fallback(
            self.lookup("unused", head_branch="v1.2.3"),
            'printf "fixture rebuild\\n"',
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"no successful build run for {SHA}", result.stdout)

    def test_release_gates_and_token_handling(self):
        # The tagged commit must be on main before anything is chosen or
        # published, and checkout must not leave a write token on disk
        # for a rebuild that installs outside packages (#700, #705).
        validate, _ = step("Validate the tag and resolve its commit")
        self.assertIn("compare/main...$sha", validate)
        self.assertIn("--check-on-main", validate)
        self.assertEqual(WORKFLOW.count("persist-credentials: false"), 2)
        rebuild, _ = step("Rebuild when no tested artifact exists")
        self.assertNotIn("GH_TOKEN", rebuild)
        self.assertNotIn("github.token", rebuild)

    def test_no_build_retains_the_existing_fallback(self):
        result = self.fallback(self.lookup("unused", matches=False), 'printf "fixture rebuild\\n"')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"no successful build run for {SHA}", result.stdout)

    def test_permission_or_network_failure_does_not_supply_empty_fallback_outputs(self):
        for lookup_failure in ({"api_status": 1}, {"api_status": 28}, {"run_status": 1}):
            with self.subTest(lookup_failure=lookup_failure):
                result = self.lookup(listing(), **lookup_failure)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse((self.work / "output").exists())
        self.assertNotRegex(WORKFLOW, re.compile(r"continue-on-error:\s*true"))


if __name__ == "__main__":
    unittest.main()
