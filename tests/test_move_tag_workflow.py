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
print("Active tag, single-line v4 switch, and main-only workflow checks passed.")
