"""Tests for the CodeQL dismissal pagination (#569). No network."""

import importlib.util
import json
import os
import pathlib
import sys
from subprocess import CompletedProcess
from unittest.mock import patch

root = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "chief_dismiss", root / ".github/scripts/chief/dismiss.py"
)
cd = importlib.util.module_from_spec(spec)
sys.modules["chief_dismiss"] = cd
os.environ.setdefault("REPO", "hothsys/x")
spec.loader.exec_module(cd)

fails = 0


def check(name, actual, expected):
    global fails
    if actual == expected:
        print("ok  ", name)
    else:
        print("FAIL", name, actual, expected)
        fails += 1


def comment(cid, login, body, created="2026-12-15T00:00:00Z"):
    return {"id": cid, "user": {"login": login}, "body": body, "created_at": created}


def slurp(pages):
    return CompletedProcess([], 0, stdout=json.dumps(pages))


# A dismissal question past the hundredth comment is found once every page
# of comments is read.
filler = [comment(i, "mindfazer", "status update") for i in range(1, 101)]
question = comment(101, "VetchTheSpy", "Dismiss the CodeQL alert py/example as a false positive?")
with patch.object(cd.subprocess, "run", return_value=slurp([filler, [question]])):
    comments = cd.api_list("repos/hothsys/x/issues/1/comments?per_page=100")
check("question past comment 100 is read", [c["id"] for c in cd.find_questions(comments)], [101])

# A thumbs-up past the first 30 reactions still counts as approval.
reactions = [{"id": i, "content": "heart", "user": {"login": "someone"}} for i in range(1, 31)]
reactions.append({"id": 31, "content": "+1", "user": {"login": cd.BOSS}})
with patch.object(cd.subprocess, "run", return_value=slurp([reactions[:30], reactions[30:]])):
    check("approval past reaction 30 counts", cd.approved([], question), "thumbs-up")

# Stale and unrelated approvals do not count: a yes before the question,
# and a thumbs-up from anyone but the owner.
with patch.object(cd.subprocess, "run", return_value=slurp([[]])):
    check(
        "yes before the question does not count",
        cd.approved([comment(50, cd.BOSS, "yes", "2026-12-14T00:00:00Z")], question),
        None,
    )
with patch.object(
    cd.subprocess,
    "run",
    return_value=slurp([[{"id": 1, "content": "+1", "user": {"login": "mindfazer"}}]]),
):
    check("non-owner thumbs-up does not count", cd.approved([], question), None)

# Incomplete or repeated pages raise instead of acting on a partial read.
for name, result in [
    ("failed page raises", CompletedProcess([], 1, stdout="", stderr="boom")),
    ("non-list page raises", slurp([{"id": 1}])),
    ("repeated item raises", slurp([[comment(1, "a", "x")], [comment(1, "a", "x")]])),
]:
    try:
        with patch.object(cd.subprocess, "run", return_value=result):
            cd.api_list("repos/hothsys/x/pulls?state=open&per_page=100")
        check(name, "no error", "RuntimeError")
    except RuntimeError:
        check(name, "RuntimeError", "RuntimeError")

# main reads open PRs through the paginated list, past the first 50.
prs = [{"id": i, "number": i} for i in range(1, 52)]
seen_paths = []


def fake_api_list(path):
    seen_paths.append(path)
    return prs if "/pulls?" in path else []


with patch.object(cd, "api_list", side_effect=fake_api_list):
    cd.main()
check("all 51 open PRs are scanned", len([p for p in seen_paths if "/comments" in p]), 51)

if fails:
    sys.exit(1)
print("all dismiss tests passed")
