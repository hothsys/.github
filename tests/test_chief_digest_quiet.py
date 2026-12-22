"""Offline quiet posting and same-day replacement."""
import importlib.util
import pathlib
import sys
from unittest.mock import patch

root = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("digest", root / ".github/scripts/chief/digest.py")
d = importlib.util.module_from_spec(spec)
spec.loader.exec_module(d)
posted = []


def fake_api(path, method="GET", body=None):
    if method == "GET":
        return posted
    if method == "POST":
        posted.append({"id": 77, "user": {"login": "admiral-worlock[bot]"}, **body})
        return posted[-1]
    assert method == "PATCH" and path.endswith("/comments/77")
    posted[0].update(body)


with (
    patch.dict(d.os.environ, {"REPO": "hothsys/test", "DIGEST_ISSUE_NUMBER": "1"}),
    patch.object(d, "api", fake_api),
):
    with (
        patch.object(sys, "argv", ["digest", "--quiet"]),
        patch.object(d, "compute") as compute,
        patch.object(d, "prose") as prose,
    ):
        d.main()
        compute.assert_not_called()
        prose.assert_not_called()
    assert posted == [
        {
            "id": 77,
            "user": {"login": "admiral-worlock[bot]"},
            "body": "<!-- factory-digest:test -->\n**test**\n\nNo activity",
        }
    ]
    data = tuple([] for _ in range(11)) + (False,)
    with (
        patch.object(sys, "argv", ["digest"]),
        patch.object(d, "compute", return_value=data),
        patch.object(d, "prose", return_value=("", None)),
    ):
        d.main()
    assert len(posted) == 1
    assert "Merged (24h)" in posted[0]["body"] and "No activity" not in posted[0]["body"]
