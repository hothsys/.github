"""Offline coverage for the one digest job (#771): which repos, activity, failures."""

import contextlib
import io
import os
import pathlib
import sys
from unittest.mock import patch

root = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / ".github/scripts"))

from chief import digest, digest_all  # noqa: E402


def check(name, got, expected):
    assert got == expected, f"{name}: expected {expected!r}, got {got!r}"
    print("ok  ", name)


def repo(name, private=False, visibility="public", archived=False):
    return {
        "full_name": f"hothsys/{name}",
        "private": private,
        "visibility": visibility,
        "archived": archived,
    }


INSTALLED = [
    {"repositories": [repo("b"), repo("secret", True, "private"), repo("old", archived=True)]},
    {"repositories": [repo("a"), repo("inner", visibility="internal"), {"full_name": "hothsys/x"}]},
]

with patch.object(digest, "api", return_value=INSTALLED):
    check("only public, unarchived repos", digest_all.included_repos(), ["hothsys/a", "hothsys/b"])

for items, expected in (
    ([], False),
    ([{"labels": [{"name": "digest"}]}], False),
    ([{"labels": []}], True),
):
    with patch.object(digest, "api", return_value=items):
        check(f"activity {items}", digest_all.had_activity("hothsys/a"), expected)


def run(broken=()):
    posted, retried = [], []

    def post(name, boss, quiet=False):
        if name in broken:
            raise OSError("boom")
        posted.append(name)
        return {"repo": name} if name.endswith("a") else None

    out = io.StringIO()
    with (
        patch.object(digest_all, "included_repos", return_value=["hothsys/a", "hothsys/b"]),
        patch.object(digest_all, "had_activity", return_value=True),
        patch.object(digest, "post_section", side_effect=post),
        patch.object(digest, "retry_summary", side_effect=lambda p: retried.append(p["repo"])),
        patch.object(digest_all.model_health, "read", return_value=(None, {"m/x:free": 2})),
        patch.object(digest_all.model_health, "report", return_value=True),
        patch.object(digest_all.time, "sleep"),
        patch.dict(os.environ, {}, clear=False),
        contextlib.redirect_stdout(out),
    ):
        code = digest_all.main()
    return code, posted, retried, out.getvalue()


code, posted, retried, _ = run()
check("every repo in turn, then second tries", (code, posted, retried), (0, ["hothsys/a", "hothsys/b"], ["hothsys/a"]))
check("saved failures apply to the run", digest.KNOWN_FAILURES, {"m/x:free": 2})
code, posted, _, out = run(broken=("hothsys/a",))
check("one failed repo does not stop the rest", (code, posted), (1, ["hothsys/b"]))
check("the failed repo is named", "no digest section for: hothsys/a" in out, True)
