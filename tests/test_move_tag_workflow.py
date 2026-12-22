"""Offline checks for the active-major tag promotion workflow."""

import os
import re
import subprocess
import textwrap
from pathlib import Path

workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/move-tag.yml").read_text()
active = re.findall(r"^  ACTIVE_MAJOR: (v[1-9][0-9]*)$", workflow, re.M)
assert len(active) == 1, "Define the active major once"
validator = re.search(r"Validate the active major\n.*?        run: \|\n(.*?)\n\n", workflow, re.S)
assert validator is not None
script = textwrap.dedent(validator.group(1))


def allows(major, requested):
    env = dict(os.environ, ACTIVE_MAJOR=major, REQUESTED_TAG=requested)
    return subprocess.run(["bash", "-c", script], env=env, capture_output=True).returncode == 0


assert allows(active[0], "")
assert allows(active[0], active[0])
assert not allows(active[0], "v999")
assert not allows("main", "")
assert allows("v4", "v4") and not allows("v4", "v3")
assert "group: move-active-major-tag" in workflow
assert "github.ref == 'refs/heads/main'" in workflow
assert 'move-tag.sh "$ACTIVE_MAJOR" "$GITHUB_SHA"' in workflow

# Promotion waits for the commit's push checks, before the write token
# is minted (#704), and the script tests run after each merge so there
# is a test run to wait on.
wait = workflow.index("Wait for green push checks on this commit")
assert wait < workflow.index("actions/create-github-app-token")
assert "push-checks-status.sh" in workflow
assert "actions: read" in workflow
tests_workflow = (
    Path(__file__).resolve().parents[1] / ".github/workflows/test-chief-scripts.yml"
).read_text()
assert "name: Chief script tests" in tests_workflow
assert "push:\n    branches: [main]" in tests_workflow
# The deploy wait must not count the tag promotion run, which now waits
# on the push checks itself.
deploy = (
    Path(__file__).resolve().parents[1] / ".github/workflows/deploy-worker.yml"
).read_text()
assert 'select(.name != "deploy" and .name != "move-tag")' in deploy
# Exercise the wait step itself against a stubbed gh: green push checks
# promote, a failed push check stops promotion on the first poll.
import json
import tempfile

root = Path(__file__).resolve().parents[1]
wait_step = workflow.split("      - name: Wait for green push checks on this commit\n", 1)[1]
wait_script = textwrap.dedent(wait_step.split("        run: |\n", 1)[1].split("\n      - id:", 1)[0])


def wait_result(conclusion):
    runs = [
        {"id": i, "name": name, "event": "push", "head_branch": "main",
         "status": "completed", "conclusion": conclusion}
        for i, name in enumerate(["Chief script tests", "Lint", "Shell lint"], 1)
    ]
    fixture = json.dumps({"total_count": len(runs), "workflow_runs": runs})
    with tempfile.TemporaryDirectory() as tmp:
        gh = Path(tmp) / "gh"
        gh.write_text("#!/usr/bin/env bash\nprintf '%s\\n' \"$FIXTURE_RUNS\"\n")
        gh.chmod(0o700)
        env = dict(os.environ, PATH=f"{tmp}{os.pathsep}{os.environ['PATH']}",
                   GITHUB_REPOSITORY="hothsys/.github", GITHUB_SHA="1" * 40,
                   FIXTURE_RUNS=fixture)
        return subprocess.run(["bash", "-c", wait_script], cwd=root, env=env,
                              capture_output=True, text=True)


green = wait_result("success")
assert green.returncode == 0, green.stdout + green.stderr
red = wait_result("failure")
assert red.returncode != 0 and "not promoting" in red.stdout, red.stdout
print("Active tag, single-line v4 switch, and main-only workflow checks passed.")
