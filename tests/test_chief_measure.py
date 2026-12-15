"""Weekly Factory Digest measurement regressions (offline fixtures only)."""

import importlib.util
import io
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / ".github/scripts/chief/measure.py"
spec = importlib.util.spec_from_file_location("chief_weekly_measure", SCRIPT)
measure = importlib.util.module_from_spec(spec)
spec.loader.exec_module(measure)


class MeasureTests(unittest.TestCase):
    def test_fractional_clock_keeps_one_typed_week_cutoff(self):
        clock = measure.NOW.replace(
            year=2026, month=1, day=15, hour=12, minute=30, second=40, microsecond=123456
        )
        old = {
            "state": "closed",
            "labels": [],
            "assignee": {"login": "outside-week"},
            "closed_at": "2026-01-08T12:30:40Z",
            "created_at": "2026-01-08T10:30:40Z",
        }
        recent = {
            **old,
            "assignee": {"login": "inside-week"},
            "closed_at": "2026-01-08T12:30:41Z",
        }

        urls = []

        def api(path, *, paginate=False):
            urls.append(path)
            if path.startswith("orgs/"):
                return [{"name": "fixture", "visibility": "public", "archived": False}]
            if "/issues?" in path:
                self.assertTrue(paginate)
                return [old, recent]
            if "/pulls?" in path:
                return []
            if "/actions/runs?" in path:
                return [{"workflow_runs": []}]
            self.fail("Unexpected live or report-write path")

        output = io.StringIO()
        with (
            patch.object(measure, "NOW", clock),
            patch.object(measure, "api", side_effect=api),
            patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 1)),
            redirect_stdout(output),
        ):
            measure.main(dry=True)
        self.assertTrue(any("since=2026-01-08T12:30:40Z" in path for path in urls))
        self.assertTrue(any("created=>=2026-01-08T12:30:40Z" in path for path in urls))
        self.assertIn("inside-week: 2.0h (1)", output.getvalue())
        self.assertNotIn("outside-week", output.getvalue())
        self.assertIn("<!-- factory-measurement -->", output.getvalue())


if __name__ == "__main__":
    sys.exit(unittest.main())
