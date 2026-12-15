"""Public surfaces fail closed before reading or writing non-public fixtures."""

import contextlib
import io
import json
import pathlib
import sys
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / ".github/scripts"))
from chief import board, board_item, measure


public = {"name": "visible-fixture", "visibility": "PUBLIC"}
private = {"name": "restricted-fixture", "visibility": "PRIVATE"}
unknown = {"name": "unknown-fixture"}


def board_items():
    for n, visibility in enumerate(("PUBLIC", "PRIVATE", "INTERNAL", None)):
        yield {
            "id": f"item-{n}",
            "status": None,
            "content": {
                "id": f"content-{n}",
                "state": "CLOSED",
                "repository": {"visibility": visibility},
            },
        }


def board_pages(query, path, **kwargs):
    if query == board.ITEMS:
        return list(board_items())
    assert query == board.REPOS and "privacy:PUBLIC" in query
    return [public, private, unknown, {"name": "internal-fixture", "visibility": "INTERNAL"}]


def board_api(query, **kwargs):
    if query == board.PROJ:
        return {
            "organization": {
                "projectV2": {
                    "id": "p",
                    "field": {
                        "id": "f",
                        "options": [
                            {"name": lane, "id": lane}
                            for lane in (
                                "Backlog",
                                "Ready",
                                "In Progress",
                                "In Review",
                                "Done",
                                "Blocked",
                            )
                        ],
                    },
                }
            }
        }
    assert query == board.REPO and kwargs["name"] == "visible-fixture", kwargs
    return {
        "repository": {
            "refs": {"nodes": []},
            "issues": {"nodes": []},
            "pullRequests": {"nodes": []},
        }
    }


out = io.StringIO()
with (
    patch.object(board, "paged", board_pages),
    patch.object(board, "gql", board_api),
    patch.object(board, "load_state", return_value=({"cards": {}, "flags": []}, False)),
    patch.object(board, "DRY", True),
    contextlib.redirect_stdout(out),
):
    board.main()
assert "item-0" in out.getvalue() and all(f"item-{n}" not in out.getvalue() for n in (1, 2, 3))

for visibility in ("PRIVATE", "INTERNAL", None):
    out = io.StringIO()
    with (
        patch.object(
            sys, "argv", ["board-item", "--repo", "org/restricted-fixture", "--issue", "7"]
        ),
        patch.object(
            board_item.board, "gql", return_value={"repository": {"visibility": visibility}}
        ) as gql,
        contextlib.redirect_stdout(out),
    ):
        board_item.main()
    gql.assert_called_once_with(board_item.REPO_VISIBILITY, org="org", name="restricted-fixture")
    assert "restricted-fixture" not in out.getvalue()


def measure_api(path, **kwargs):
    if path.startswith("orgs/"):
        assert "type=public" in path
        return [
            {"name": name, "visibility": vis, "archived": False}
            for name, vis in [
                ("visible-fixture", "public"),
                ("restricted-fixture", "private"),
                ("internal-fixture", "internal"),
                ("unknown-fixture", None),
            ]
        ]
    assert "/visible-fixture/" in path, path
    return []


nodes = [{"content": item["content"], "status": {"name": "Blocked"}} for item in board_items()]
cache = {
    "cards": {
        "content-0": {"flips": [measure.NOW.timestamp()]},
        "content-1": {"flips": [measure.NOW.timestamp()] * 2},
    },
    "flags": [{"kind": "flip-cap", "card": "restricted-fixture#7"}],
}
out = io.StringIO()
with (
    patch.object(measure, "api", measure_api),
    patch.object(
        measure.subprocess,
        "run",
        return_value=SimpleNamespace(
            returncode=0,
            stdout=json.dumps(
                {
                    "data": {
                        "organization": {
                            "projectV2": {
                                "items": {
                                    "totalCount": len(nodes),
                                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                                    "nodes": nodes,
                                }
                            }
                        }
                    }
                }
            ),
        ),
    ),
    patch("builtins.open", return_value=io.StringIO(json.dumps(cache))),
    contextlib.redirect_stdout(out),
):
    measure.main(True)
assert "1 card in Blocked" in out.getvalue()
assert "1 cards at 1" in out.getvalue() and "cards at 2" not in out.getvalue()
assert "restricted-fixture" not in out.getvalue()
print("public surfaces accept only public repositories")
