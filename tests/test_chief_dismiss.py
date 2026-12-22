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

# No-write boundary: an earlier eligible dismissal is planned, then a later
# PR's comments page fails. The pass must raise with zero write calls, so the
# earlier item is never dismissed on an incomplete pass. Mocked transport only.
early_q = comment(201, "VetchTheSpy", "Dismiss the CodeQL alert py/example as a false positive?")
late_q = comment(202, "VetchTheSpy", "Dismiss the CodeQL alert py/other as a false positive?")
boss_plus = [{"id": 1, "content": "+1", "user": {"login": cd.BOSS}}]
two_prs = [{"id": 1, "number": 1}, {"id": 2, "number": 2}]


def run_with_late_failure(late_path):
    def fake(path):
        if "/pulls?" in path:
            return two_prs
        if "/issues/1/comments" in path:
            return [early_q]
        if "/issues/2/comments" in path:
            if late_path == "comments":
                raise RuntimeError("incomplete comments page")
            return [late_q]
        if "/comments/201/reactions" in path:
            return boss_plus
        if "/comments/202/reactions" in path:
            raise RuntimeError("incomplete reactions page")
        raise AssertionError(f"unexpected read: {path}")

    def fake_api(path, method="GET", payload=None, quiet=False):
        if method == "GET" and "code-scanning/alerts?" in path:
            return [{"number": 7, "rule": {"id": "py/example"}}]
        raise AssertionError(f"unexpected write: {method} {path}")

    writes = []
    real_fake_api = fake_api

    def recording_api(path, method="GET", payload=None, quiet=False):
        if method != "GET":
            writes.append((method, path))
        return real_fake_api(path, method, payload, quiet)

    try:
        with (
            patch.object(cd, "api_list", side_effect=fake),
            patch.object(cd, "api", side_effect=recording_api),
        ):
            cd.main()
        return "no error", writes
    except RuntimeError:
        return "RuntimeError", writes


for late in ("comments", "reactions"):
    outcome, writes = run_with_late_failure(late)
    check(f"late failed {late} page raises", outcome, "RuntimeError")
    check(f"late failed {late} page makes zero write calls", writes, [])

# A done marker from anyone but the Admiral does not close a question, and
# a yes does not approve when several questions are open.
planted = comment(300, "someone", f"<!-- {cd.DONE_MARK}-101 -->")
check("planted done marker is ignored", [c["id"] for c in cd.find_questions([question, planted])], [101])
real_done = comment(301, "admiral-worlock[bot]", f"<!-- {cd.DONE_MARK}-101 -->\nDismissed: 1 alert")
check("Admiral done marker closes the question", cd.find_questions([question, real_done]), [])
with patch.object(cd.subprocess, "run", return_value=slurp([[]])):
    check(
        "yes with several open questions does not count",
        cd.approved(
            [comment(302, cd.BOSS, "yes", "2026-12-16T00:00:00Z")], question, allow_yes=False
        ),
        None,
    )

if fails:
    sys.exit(1)
print("all dismiss tests passed")
