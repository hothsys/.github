"""Tests for who the nudge targets once agent: and status: labels are gone. No network."""
import importlib.util, pathlib, sys

root = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("chief_nudge", root / ".github/scripts/chief/nudge.py")
n = importlib.util.module_from_spec(spec)
spec.loader.exec_module(n)
cfg = {"instinct": "mindfazer", "muse": "VetchTheSpy"}
fails = 0
def check(name, a, b):
    global fails
    if a == b: print("ok  ", name)
    else: print("FAIL", name, a, b); fails += 1
def issue(assignees, has_branch, labels=()):
    return {"is_pr": False, "has_branch": has_branch, "assignees": [{"login": a} for a in assignees], "labels": [{"name": l} for l in labels]}

check("assigned to mindfazer with a branch: nudge mindfazer", n.targets_for(issue(["mindfazer"], True), cfg), ["mindfazer"])
check("assigned to Vetch with a branch: nudge Vetch", n.targets_for(issue(["VetchTheSpy"], True), cfg), ["VetchTheSpy"])
check("assigned but no branch yet: still a target (24h gate is in decide_nudge)", n.targets_for(issue(["mindfazer"], False), cfg), ["mindfazer"])
check("assigned to the Boss only: nobody to nudge", n.targets_for(issue(["hgosalia"], True), cfg), [])
check("Boss plus an agent: the agent", n.targets_for(issue(["hgosalia", "VetchTheSpy"], True), cfg), ["VetchTheSpy"])
check("no assignee: nobody", n.targets_for(issue([], True), cfg), [])
check("needs-human still blocks a nudge", n.targets_for(issue(["mindfazer"], True, ["needs-human"]), cfg), [])
check("an old agent label alone no longer targets", n.targets_for(issue([], True, ["agent:mindfazer", "status:in-progress"]), cfg), [])
pr = {"is_pr": True, "draft": False, "labels": [], "requested_reviewers": [{"login": "VetchTheSpy"}], "user": {"login": "mindfazer"}}
check("PR: requested reviewer is nudged", n.targets_for(pr, cfg), ["VetchTheSpy"])
check("branch pattern", sorted(int(m.group(1)) for b in ["fix/issue-73-x", "feat/#12-y", "main", "chore/5-z"] if (m := n.BRANCH.match(b))), [5, 12, 73])
import datetime as dt
now = dt.datetime(2026, 12, 6, 12, 0, tzinfo=dt.timezone.utc)
dcfg = dict(cfg, idle=3.0, muse_extra=2.0, cooldown=24.0, no_branch_idle=24.0)
def ago(h): return now - dt.timedelta(hours=h)
nb = issue(["mindfazer"], False)
check("branchless idle 5h: no nudge", n.decide_nudge(nb, now, ago(5), None, dcfg), None)
check("branchless idle 23h: no nudge", n.decide_nudge(nb, now, ago(23), None, dcfg), None)
check("branchless idle 25h: nudge", n.decide_nudge(nb, now, ago(25), None, dcfg)[0], "mindfazer")
check("branchless 25h after the assignee's own reply: nudged again (activity time is that reply)", n.decide_nudge(nb, now, ago(25), None, dcfg)[0], "mindfazer")
check("branchless 5h after the assignee's own reply: no nudge", n.decide_nudge(nb, now, ago(5), None, dcfg), None)
check("branchless nudge text asks to start or say what blocks", "start the work" in n.nudge_text("mindfazer", 30, dcfg, True), True)
check("branch nudge text asks for status", "short status" in n.nudge_text("mindfazer", 30, dcfg, False), True)
check("reviewer nudge text asks for the review", "waiting on your review" in n.nudge_text("VetchTheSpy", 30, dcfg, False, reviewer=True), True)
check("reviewer nudge action item is the review", "- [ ] Review the PR." in n.nudge_text("VetchTheSpy", 30, dcfg, False, reviewer=True), True)
check("author nudge action item stays a status", "- [ ] Post a status update." in n.nudge_text("mindfazer", 30, dcfg, False), True)
boss_item = {"body": "Why\n\n## Action Items\n- [ ] Boss (@hgosalia): decide"}
check("waiting on the Boss: not nudged", n.waiting_on_boss(boss_item, [{"body": "ok\n\nAction items\n"}]), True)
check("not waiting on the Boss", n.waiting_on_boss({"body": "x"}, []), False)
check("branchless idle 25h, nudged 2h ago: cooldown", n.decide_nudge(nb, now, ago(25), ago(2), dcfg), None)
check("branch idle 4h: still nudged at 3h threshold", n.decide_nudge(issue(["mindfazer"], True), now, ago(4), None, dcfg)[0], "mindfazer")
check("branchless Boss-only: nobody", n.decide_nudge(issue(["hgosalia"], False), now, ago(99), None, dcfg), None)
check("branchless needs-human: nobody", n.decide_nudge(issue(["mindfazer"], False, ["needs-human"]), now, ago(99), None, dcfg), None)
# The board result is scoped to the actual Ready lane and never partial.

def box(repo, number, node, state="open", kind="Issue"):
    return {
        "id": number,
        "project_url": n.PROJECT_URL,
        "archived_at": None,
        "content_type": kind,
        "content": {
            "repository_url": "https://api.github.com/repos/" + repo,
            "url": f"https://api.github.com/repos/{repo}/issues/{number}",
            "number": number,
            "node_id": node,
            "state": state,
        },
    }


def pages(spec):
    calls = []

    def load(url):
        calls.append(url)
        return spec[url]

    return load, calls


start = n.ready_url()
next_page = n.ready_url("page2")
link = f'<{next_page}>; rel="next"'
repo = "hothsys/.github"
meta = "https://api.github.com/repos/" + repo
public = ({"full_name": repo, "visibility": "public", "private": False}, "")
a = box(repo, 10, "I_10")
b = box("hothsys/delta", 11, "I_11")
c = box(repo, 12, "I_12")
load, calls = pages({meta: public, start: ([a, b], link), next_page: ([c], "")})
check("collect complete Ready membership in this repo", n.ready_for_repo(repo, load), {"I_10", "I_12"})
check("pagination advances once", calls, [meta, start, next_page])
load, calls = pages({meta: ({"full_name": repo, "visibility": "private", "private": True}, "")})
check("private repository has no Ready notices", n.ready_for_repo(repo, load), set())
check("private repo does not query the board", calls, [meta])
for wrong in ("hgosalia/team", "hothsys/starter-template", "hothsys/demo-repository"):
    check("unlisted repo does not query: " + wrong, n.ready_for_repo(wrong, lambda _: 1/0), set())
for name, entries in (
    ("malformed later page", {meta: public, start: ([a], link), next_page: ({}, "")}),
    ("repeated cursor", {meta: public, start: ([a], link), next_page: ([c], link)}),
    ("duplicate membership across pages", {meta: public, start: ([a], link), next_page: ([a], "")}),
    ("full page with missing pagination", {meta: public, start: ([box(repo, i, f"I_{i}") for i in range(1, 101)], "")}),
    ("foreign link", {meta: public, start: ([a], '<https://example.invalid/fake>; rel="next"')}),
):
    load, _ = pages(entries)
    try:
        n.ready_for_repo(repo, load)
    except ValueError:
        check(name + " fails closed", True, True)
    else:
        check(name + " fails closed", False, True)
check("status-only reply cannot restart branchless idle", n.last_activity("2026-12-06T01:00:00Z", [{"user": {"login": "mindfazer"}, "body": "Status only", "created_at": "2026-12-06T11:00:00Z"}], [], [], "chief", {"mindfazer"}), n.parse_ts("2026-12-06T01:00:00Z"))
check("concrete blocker declaration is activity", n.last_activity("2026-12-06T01:00:00Z", [{"user": {"login": "mindfazer"}, "body": "Depends on: #7", "created_at": "2026-12-06T11:00:00Z"}], [], [], "chief", {"mindfazer"}), n.parse_ts("2026-12-06T11:00:00Z"))
check("branchless nudge asks for work or a blocker", "Push a branch or state the blocker" in n.nudge_text("mindfazer", 4, dcfg, True), True)
check("branchless nudge stays visible to the board activity report", n.nudge_text("mindfazer", 4, dcfg, True).splitlines()[1].startswith("No branch or PR yet after about 4 hours. @mindfazer, start"), True)
check("Vetch branchless Ready wait is 3h", n.decide_nudge(issue(["VetchTheSpy"], False), now, ago(4), None, dict(dcfg, no_branch_idle=3.0))[0], "VetchTheSpy")
check("ordinary reviews retain Vetch's extra time", n.decide_nudge(pr, now, ago(4), None, dcfg), None)
# Exercise the whole nudge run with inert offline fixtures before any posting.
from unittest.mock import patch


def run_nudges(ready_result):
    posts = []
    def items(path):
        if "/branches?" in path:
            return [{"name": "fix/issue-20-fixture"}]
        if "/issues?" in path:
            return [dict(issue(["mindfazer"], False), number=num, node_id=f"I_{num}", created_at="2020-01-01T12:00:00Z") for num in (10, 11, 20)]
        if "/pulls?" in path:
            return [dict(pr, number=30, head={"repo": {"full_name": repo}}, created_at="2020-01-01T12:00:00Z")]
        return []
    def writes(repo, number, body):
        posts.append(f"repos/{repo}/issues/{number}/comments")
        return True, None
    with patch.dict(n.os.environ, {"REPO": repo, "INSTINCT_LOGIN": "mindfazer", "MUSE_LOGIN": "VetchTheSpy"}, clear=True), patch.object(n, "api_list", items), patch.object(n, "post_nudge", writes), patch.object(n, "ready_for_repo", side_effect=ready_result), patch.object(n.sys, "argv", ["test"]):
        n.main()
    return posts

check("only actual Ready branchless items post", run_nudges(lambda _: {"I_10"}), [f"repos/{repo}/issues/{i}/comments" for i in (10,20,30)])
check("unverified board makes zero branchless posts, keeps normal nudges", run_nudges(ValueError("incomplete")), [f"repos/{repo}/issues/{i}/comments" for i in (20,30)])
# Keep the real delivery path to exercise subprocess error handling, but stub all I/O.
import contextlib
import io
import subprocess


def delivery(dry=False, failure_stdout="", launch_error=False):
    posts = []

    def items(path):
        if "/pulls?" in path:
            return [dict(pr, number=num, head={"repo": {"full_name": repo}}, created_at="2020-01-01T12:00:00Z") for num in (30, 31)]
        return []

    def post(args, *, capture_output, text, errors):
        assert args[:4] == ["gh", "api", "-X", "POST"]
        assert args[5] == "--include" and capture_output and text and errors == "replace"
        posts.append(args[4])
        if args[4].endswith("/30/comments"):
            if launch_error:
                raise OSError("PRIVATE_LAUNCH_ERROR")
            return subprocess.CompletedProcess(args, 1, failure_stdout, "gh: HTTP 403\nPRIVATE_FIXTURE_DATA\n::error::untrusted")
        return subprocess.CompletedProcess(args, 0, "{}", "")

    output = io.StringIO()
    argv = ["test", "--dry-run"] if dry else ["test"]
    with patch.dict(n.os.environ, {"REPO": repo, "INSTINCT_LOGIN": "mindfazer", "MUSE_LOGIN": "VetchTheSpy", "MAX_NUDGES": "1"}, clear=True), patch.object(n, "api_list", items), patch.object(n.subprocess, "run", post), patch.object(n.sys, "argv", argv), contextlib.redirect_stdout(output):
        n.main()
    return posts, output.getvalue()


def warnings(output):
    return [line for line in output.splitlines() if line.startswith("::warning::")]


response = "HTTP/2.0 403 PRIVATE_REASON\r\nX-Private: PRIVATE_HEADER\r\n\r\nPRIVATE_BODY\nHTTP/2.0 500 spoofed"
posts, output = delivery(failure_stdout=response)
check("403 does not consume the delivery cap or stop the next post", posts, [f"repos/{repo}/issues/{i}/comments" for i in (30, 31)])
check("403 logs only the status from the response line", warnings(output), ["::warning::#30: nudge delivery failed (HTTP 403)"])
check("no output from response or subprocess reaches the log", any(marker in output for marker in ("PRIVATE_", "::error::untrusted", "HTTP 500", "X-Private")), False)
check("one accepted and one rejected post are counted separately", output.splitlines()[-1], "done, 1 nudge(s) delivered, 1 rejected")
for name, raw, launch_error in (
    ("no HTTP response", "", False),
    ("status-looking text in body", "PRIVATE_BODY\nHTTP/2.0 403 Forbidden", False),
    ("malformed or overlong status", "HTTP/2.0 4039 PRIVATE_BODY", False),
    ("success status on command failure", "HTTP/2 201 PRIVATE_BODY", False),
    ("no subprocess could launch", "", True),
):
    _, output = delivery(failure_stdout=raw, launch_error=launch_error)
    check(name + " uses only the fixed fallback", warnings(output), ["::warning::#30: nudge delivery failed"])
    check(name + " leaks no diagnostic text", any(marker in output for marker in ("PRIVATE_", "::error::untrusted", "HTTP 403")), False)
posts, output = delivery(dry=True)
check("dry run never posts", posts, [])
check("dry run counts selections rather than deliveries", output.splitlines()[-1], "done, 1 nudge(s) selected (dry run)")

sys.exit(1 if fails else 0)
