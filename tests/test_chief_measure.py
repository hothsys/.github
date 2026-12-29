"""Weekly measurement tests: board read (#567) and week cutoff. No network."""

import contextlib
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


def page(nodes, has_next, cursor=None, total=None):
    return CompletedProcess(
        [],
        0,
        stdout=json.dumps(
            {
                "data": {
                    "organization": {
                        "projectV2": {
                            "items": {
                                "totalCount": len(nodes) if total is None else total,
                                "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
                                "nodes": nodes,
                            }
                        }
                    }
                }
            }
        ),
    )


def raw_page(items):
    return CompletedProcess(
        [],
        0,
        stdout=json.dumps(
            {"data": {"organization": {"projectV2": {"items": items}}}}
        ),
    )


# Two pages: Blocked cards on both count, private cards never do, and a
# card repeated across pages is counted once.
pages = [
    page(
        [card("a", "Blocked"), card("b", "Ready"), card("p", "Blocked", "PRIVATE")],
        True,
        "c1",
        total=5,
    ),
    page([card("c", "Blocked"), card("a", "Blocked")], False, total=5),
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
    side_effect=[
        page([card("a", "Blocked")], True, "c1", total=2),
        CompletedProcess([], 1, stdout=""),
    ],
):
    check("failed later page is unavailable", cm.board_cards(), None)

# GraphQL errors and a missing cursor with hasNextPage are also unavailable.
with patch.object(
    cm.subprocess,
    "run",
    return_value=CompletedProcess([], 0, stdout=json.dumps({"errors": [{"message": "x"}]})),
):
    check("graphql errors are unavailable", cm.board_cards(), None)
with patch.object(
    cm.subprocess, "run", return_value=page([card("a", "Blocked")], True, None, total=2)
):
    check("missing cursor is unavailable", cm.board_cards(), None)

# Paging metadata must be explicit: a missing or non-boolean hasNextPage is
# unavailable, never treated as the terminal page.
for name, page_info in [
    ("missing hasNextPage", {"endCursor": None}),
    ("string hasNextPage", {"hasNextPage": "false", "endCursor": None}),
    ("integer hasNextPage", {"hasNextPage": 0, "endCursor": None}),
]:
    bad = raw_page(
        {"totalCount": 1, "pageInfo": page_info, "nodes": [card("a", "Blocked")]}
    )
    with patch.object(cm.subprocess, "run", return_value=bad):
        check(f"{name} is unavailable", cm.board_cards(), None)

# A repeated cursor stalls instead of looping, and an empty page that
# claims more pages remain is incomplete.
with patch.object(
    cm.subprocess,
    "run",
    side_effect=[
        page([card("a", "Blocked")], True, "c1", total=3),
        page([card("b", "Blocked")], True, "c1", total=3),
    ],
):
    check("repeated cursor is unavailable", cm.board_cards(), None)
with patch.object(
    cm.subprocess, "run", return_value=page([], True, "c1", total=1)
):
    check("empty page with hasNextPage is unavailable", cm.board_cards(), None)

# Malformed rows fail the read instead of raising or being skipped.
for name, row in [
    ("non-object row", "a"),
    ("non-object status", {"status": "Blocked", "content": card("a", "Blocked")["content"]}),
    ("non-object content", {"status": {"name": "Blocked"}, "content": "a"}),
    (
        "non-object repository",
        {"status": {"name": "Blocked"}, "content": {"id": "a", "repository": "PUBLIC"}},
    ),
    ("public card without id", card(None, "Blocked")),
    ("public card with empty id", card("", "Blocked")),
]:
    with patch.object(cm.subprocess, "run", return_value=page([row], False)):
        check(f"{name} is unavailable", cm.board_cards(), None)

# totalCount must agree across pages and with the rows actually read.
with patch.object(
    cm.subprocess,
    "run",
    side_effect=[
        page([card("a", "Blocked")], True, "c1", total=2),
        page([card("b", "Blocked")], False, total=3),
    ],
):
    check("totalCount changing across pages is unavailable", cm.board_cards(), None)
with patch.object(
    cm.subprocess, "run", return_value=page([card("a", "Blocked")], False, total=2)
):
    check("rows short of totalCount is unavailable", cm.board_cards(), None)
with patch.object(
    cm.subprocess,
    "run",
    return_value=page([card("a", "Blocked")], True, "c1", total=1),
):
    check("hasNextPage at totalCount is unavailable", cm.board_cards(), None)

# The read is bounded: a board larger than the page bound is unavailable
# after one page, not followed forever.
calls = []


def huge_board(cmd, **kwargs):
    calls.append(cmd)
    return page([card("a", "Blocked")], True, "c1", total=cm.BOARD_MAX_PAGES * 100 + 1)


with patch.object(cm.subprocess, "run", side_effect=huge_board):
    check("board past the page bound is unavailable", cm.board_cards(), None)
check("page bound stops after the first page", len(calls), 1)


# Rendered measurement: lane flips and Blocked depth include page two, the
# private card on page two stays excluded, and an incomplete later page
# renders both counters unavailable.
def render(board_pages):
    state = {
        "cards": {
            "a": {"flips": [cm.NOW.timestamp()]},
            "c": {"flips": [cm.NOW.timestamp()] * 2},
            "p": {"flips": [cm.NOW.timestamp()] * 3},
        },
        "flags": [],
    }
    out = io.StringIO()
    with (
        patch.object(cm, "api", return_value=[]),
        patch.object(cm.subprocess, "run", side_effect=board_pages),
        patch("builtins.open", return_value=io.StringIO(json.dumps(state))),
        contextlib.redirect_stdout(out),
    ):
        cm.main(True)
    return out.getvalue()


rendered = render(
    [
        page([card("a", "Blocked")], True, "c1", total=3),
        page([card("c", "Blocked"), card("p", "Blocked", "PRIVATE")], False, total=3),
    ]
)
check("rendered depth counts Blocked from page two", "2 cards in Blocked" in rendered, True)
check("rendered lane flips include page two", "2 cards at 1" in rendered, True)
check("rendered lane flips exclude the private card", "3 cards at 1" not in rendered, True)

rendered = render(
    [
        page([card("a", "Blocked")], True, "c1", total=2),
        page([card("c", "Blocked")], False, total=3),
    ]
)
check(
    "incomplete later page renders depth unavailable",
    "Owner-queue depth: unavailable" in rendered,
    True,
)
check(
    "incomplete later page renders lane flips unavailable",
    "Lane flips in 24h: unavailable" in rendered,
    True,
)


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
            if "/actions/artifacts?" in path:
                return {"artifacts": []}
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
        self.assertIn("Admiral model calls: none recorded (ceiling 1000/day)", output.getvalue())
        self.assertIn("inside-week: 2.0h (1)", output.getvalue())
        self.assertNotIn("outside-week", output.getvalue())
        self.assertIn("<!-- factory-measurement -->", output.getvalue())

    def test_model_calls_come_from_the_call_records(self):
        clock = cm.dt.datetime(2026, 1, 15, 12, tzinfo=cm.dt.timezone.utc)

        def record(name, day):
            return {"name": name, "created_at": f"2026-01-{day:02d}T12:00:00Z"}

        first = [record("chief-model-calls-12-digest-1", 14)] + [record("chief-backlog-replies", 14)] * 99
        second = [record("chief-model-calls-2-triage-1", 8), record("chief-model-calls-99-sweep-1", 7)]

        def api(path, *, paginate=False):
            if path.startswith("repos/hothsys/broken/"):
                raise RuntimeError("no access")
            return {"artifacts": first if path.endswith("page=1") else second}

        with patch.object(cm, "NOW", clock), patch.object(cm, "api", side_effect=api):
            self.assertEqual(
                cm.model_calls_line(["a"]),
                "- Admiral model calls: about 2/day this week (ceiling 1000/day)",
            )
            first = first[:1]
            self.assertEqual(
                cm.model_calls_line(["a", "broken"]),
                "- Admiral model calls: about 12/day over the 1 day(s) recorded so far, "
                "at least: 1 repo unread (ceiling 1000/day)",
            )


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(MeasureTests)
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    if fails or not result.wasSuccessful():
        sys.exit(1)
    print("all measure tests passed")
