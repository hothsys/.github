"""Tracker closure is never caused by an earlier PR's Part of link (#637)."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class TrackerClosure(unittest.TestCase):
    def test_old_entrypoint_cannot_even_call_github(self):
        with tempfile.TemporaryDirectory() as directory:
            sentinel = Path(directory) / "called"
            gh = Path(directory) / "gh"
            gh.write_text('#!/bin/sh\ntouch "$SENTINEL"\nexit 1\n')
            gh.chmod(0o700)
            result = subprocess.run(
                [sys.executable, ROOT / ".github/scripts/chief.py", "close-trackers"],
                env={**os.environ, "PATH": f"{directory}:{os.environ['PATH']}", "SENTINEL": str(sentinel)},
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertFalse(sentinel.exists())
            self.assertIn("Tracker closer disabled", result.stdout)

    def test_sweep_has_no_tracker_closer(self):
        workflow = ROOT / ".github/workflows/reusable-chief-sweep.yml"
        self.assertNotIn("close-trackers", workflow.read_text())


if __name__ == "__main__":
    unittest.main()
