"""Weekly measurement tests: board read (#567) and week cutoff. No network."""

import importlib.util
import io
import json
import pathlib
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from subprocess import CompletedProcess
from unittest.mock import patch

root = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "chief_measure", root / ".github/scripts/chief/measure.py"
)
cm = importlib.util.module_from_spec(spec)
sys.modules["chief_measure"] = cm
spec.loader.exec_module(cm)

fails = 0


def check(name, actual, expected):
    global fails
    if actual == expected:
        print("ok  ", name)
    else:
        print("FAIL", name, actual, expected)
        fails += 1


def card(cid, lane, visibility="PUBLIC"):
    return {
        "status": {"name": lane},
        "content": {"id": cid, "repository": {"visibility": visibility}},
    }


def page(nodes, has_next, cursor=None):
    return CompletedProcess(
        [],
        0,
        stdout=json.dumps(
            {
                "data": {
                    "organization": {
                        "projectV2": {
                            "items": {
                                "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
                                "nodes": nodes,
                            }
                        }
                    }
                }
            }
        ),
    )


# Two pages: Blocked cards on both count, private cards never do, and a
# card repeated across pages is counted once.
pages = [
    page([card("a", "Blocked"), card("b", "Ready"), card("p", "Blocked", "PRIVATE")], True, "c1"),
    page([card("c", "Blocked"), card("a", "Blocked")], False),
]
calls = []


def fake_run(cmd, **kwargs):
    calls.append(cmd)
    return pages[len(calls) - 1]


with patch.object(cm.subprocess, "run", side_effect=fake_run):
    cards = cm.board_cards()
check("both pages read, public only, deduplicated", cards, {"a": "Blocked", "b": "Ready", "c": "Blocked"})
check("depth counts Blocked from both pages", sum(s == "Blocked" for s in cards.values()), 2)
check("second page follows the cursor", "after=c1" in calls[1], True)
check("first page sends no cursor", any(a.startswith("after=") for a in calls[0]), False)

# A failed second page makes the whole read unavailable, never partial.
with patch.object(
    cm.subprocess,
    "run",
    side_effect=[page([card("a", "Blocked")], True, "c1"), CompletedProcess([], 1, stdout="")],
):
    check("failed later page is unavailable", cm.board_cards(), None)

# GraphQL errors and a missing cursor with hasNextPage are also unavailable.
with patch.object(
    cm.subprocess,
    "run",
    return_value=CompletedProcess([], 0, stdout=json.dumps({"errors": [{"message": "x"}]})),
):
    check("graphql errors are unavailable", cm.board_cards(), None)
with patch.object(cm.subprocess, "run", return_value=page([card("a", "Blocked")], True, None)):
    check("missing cursor is unavailable", cm.board_cards(), None)

# Weekly cutoff regression from #611: one typed week cutoff, so a fractional
# clock cannot shift the boundary between the query strings and comparisons.
class MeasureTests(unittest.TestCase):
    def test_fractional_clock_keeps_one_typed_week_cutoff(self):
        clock = cm.NOW.replace(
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
            patch.object(cm, "NOW", clock),
            patch.object(cm, "api", side_effect=api),
            patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 1)),
            redirect_stdout(output),
        ):
            cm.main(dry=True)
        self.assertTrue(any("since=2026-01-08T12:30:40Z" in path for path in urls))
        self.assertTrue(any("created=>=2026-01-08T12:30:40Z" in path for path in urls))
        self.assertIn("inside-week: 2.0h (1)", output.getvalue())
        self.assertNotIn("outside-week", output.getvalue())
        self.assertIn("<!-- factory-measurement -->", output.getvalue())


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(MeasureTests)
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    if fails or not result.wasSuccessful():
        sys.exit(1)
    print("all measure tests passed")
