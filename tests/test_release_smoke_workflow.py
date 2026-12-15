#!/usr/bin/env python3
"""Shape tests for the release smoke-test reusable workflow (#576).

Stdlib only, like the other chief script tests: the workflow YAML is
checked as text for the contract callers depend on (workflow_call inputs,
macOS runner default, read-only permissions, downloading the published
release asset rather than rebuilding, and delegating to the tested
script). Behavior lives in tests/test_release_smoke_test.sh.
"""

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKFLOW = os.path.join(ROOT, ".github", "workflows", "reusable-release-smoke-test.yml")
SELF_TEST = os.path.join(ROOT, ".github", "workflows", "test-release-smoke-test.yml")

failures = []


def check(label, condition):
    print(("ok   " if condition else "FAIL ") + label)
    if not condition:
        failures.append(label)


with open(WORKFLOW) as fh:
    wf = fh.read()

check("reusable is workflow_call only", "workflow_call:" in wf)
check(
    "no caller triggers leak into the reusable",
    not re.search(r"^  (push|pull_request|schedule):", wf, re.M),
)

for name in (
    "tag",
    "artifact-pattern",
    "launcher",
    "expected-files",
    "executable-files",
    "health-url",
    "health-command",
    "launch-command",
    "timeout-seconds",
    "repository",
    "runs-on",
):
    check(f"input {name} declared", re.search(rf"^      {re.escape(name)}:", wf, re.M) is not None)

check("macos runner by default", "default: macos-latest" in wf)
check("job runs on the runs-on input", "runs-on: ${{ inputs.runs-on }}" in wf)
check("read-only contents permission", "contents: read" in wf)
check("no write permission anywhere", "contents: write" not in wf)
check(
    "downloads the published release asset",
    "gh release download" in wf and "--pattern" in wf,
)
check("exactly one asset must match the pattern", "exactly one" in wf)
check(
    "delegates to the tested script from the pinned ref",
    "job.workflow_repository" in wf
    and "job.workflow_sha" in wf
    and ".github/scripts/release-smoke-test.sh" in wf,
)
check("failure log uploaded for visibility", "if: failure()" in wf and "upload-artifact" in wf)
check("job has a timeout", "timeout-minutes:" in wf)

with open(SELF_TEST) as fh:
    self_test = fh.read()

check("self-test runs on macos", "runs-on: macos-latest" in self_test)
check(
    "self-test exercises the fixture archives",
    "tests/test_release_smoke_test.sh" in self_test,
)

sys.exit(1 if failures else 0)
