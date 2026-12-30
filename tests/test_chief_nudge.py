"""Tests for who the nudge targets once agent: and status: labels are gone. No network."""
import importlib.util, pathlib, re, sys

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
boss_item = {"user": {"login": "mindfazer"}, "body": "Why\n\n## Action Items\n- [ ] Boss (@hgosalia): decide"}
check("waiting on the Boss: not nudged", n.waiting_on_boss(boss_item, [{"body": "ok\n\nAction items\n"}]), True)
check("outside None does not clear the Boss wait", n.waiting_on_boss(boss_item, [{"user": {"login": "outsider"}, "body": "## Action Items\nNone"}]), True)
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
        "updated_at": "2026-12-01T12:00:00Z",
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
load, _ = pages({meta: public, start: ([a, c], "")})
check("lane members carry the lane-entry time", n.lane_members(repo, load),
      {"I_10": n.parse_ts("2026-12-01T12:00:00Z"), "I_12": n.parse_ts("2026-12-01T12:00:00Z")})
check("Blocked is a readable lane", "status%3ABlocked" in n.ready_url(lane="Blocked"), True)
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
check("PR repeat before three hours skips", n.decide_nudge(pr, now, ago(10), ago(2.99), dcfg), None)
check("PR repeat after three hours still targets agent reviewer", n.decide_nudge(pr, now, ago(3), ago(3), dcfg), ("VetchTheSpy", 3.0))
check("PR activity resets the repeat idle clock", n.decide_nudge(pr, now, ago(2), ago(6), dcfg), None)
check("issue with branch keeps the 24h repeat cooldown", n.decide_nudge(issue(["mindfazer"], True), now, ago(10), ago(3), dcfg), None)
for label in ("needs-human", "no-chief"):
    check(f"PR repeat still skips {label}", n.decide_nudge(dict(pr, labels=[{"name": label}]), now, ago(10), ago(4), dcfg), None)
check("draft PR still skips repeat", n.decide_nudge(dict(pr, draft=True), now, ago(10), ago(4), dcfg), None)
check("no human gets a reminder", n.targets_for(dict(pr, user={"login": "hgosalia"}, requested_reviewers=[]), cfg), [])
pr30 = dict(pr, number=30)
check("PR repeat skips a human-only review queue", n.pr_repeat_blocked(dict(pr30, requested_reviewers=[{"login": "hgosalia"}]), [], set(), dcfg), True)
check("PR repeat skips a trusted open owner action", n.pr_repeat_blocked(dict(pr30, body=boss_item["body"]), [], set(), dcfg), True)
block = {"user": {"login": "mindfazer"}, "body": "Blocked by #31"}
check("PR repeat skips a verified open blocker", n.pr_repeat_blocked(pr30, [block], {30, 31}, dcfg), True)
check("closed blocker does not prevent a PR repeat", n.pr_repeat_blocked(pr30, [block], {30}, dcfg), False)
check("outside comment cannot block repeat reminders", n.pr_repeat_blocked(pr30, [dict(block, user={"login": "outsider"})], {30, 31}, dcfg), False)

# Lane reminder cadences (#734): exact boundaries, selection, and stop conditions.
lcfg = dict(cfg, boss="hgosalia")
def lane(item, lane_name, since_h, act_h=None, prev_h=None, linked=False):
    return n.decide_lane_reminder(item, lane_name, ago(since_h) if since_h is not None else None,
                                  now, ago(since_h if act_h is None else act_h),
                                  ago(prev_h) if prev_h is not None else None, lcfg,
                                  has_linked_pr=linked)
ra, ru = issue(["mindfazer"], False), issue([], False)
bh = issue(["mindfazer"], False, ["needs-human"])
check("Ready assigned just before 2h: no reminder", lane(ra, "Ready", 1.99), None)
check("Ready assigned at exactly 2h: remind the agent", lane(ra, "Ready", 2.0), ("ready-assigned", ["mindfazer"], 2.0))
check("Ready assigned repeat just before 2h after last reminder", lane(ra, "Ready", 50, prev_h=1.99), None)
check("Ready assigned repeat at exactly 2h after last reminder", lane(ra, "Ready", 50, prev_h=2.0)[0], "ready-assigned")
check("Ready unassigned just before 3h: no reminder", lane(ru, "Ready", 2.99), None)
check("Ready unassigned at exactly 3h: ask both agents", lane(ru, "Ready", 3.0), ("ready-unassigned", ["mindfazer", "VetchTheSpy"], 3.0))
check("Blocked needs-human just before 6h: no reminder", lane(bh, "Blocked", 5.99), None)
check("Blocked needs-human at exactly 6h: tag the owner", lane(bh, "Blocked", 6.0), ("blocked-needs-human", ["hgosalia"], 6.0))
check("Blocked needs-human repeat at exactly 6h", lane(bh, "Blocked", 50, prev_h=6.0)[0], "blocked-needs-human")
check("lane change starts the new clock: old activity, new lane", lane(ra, "Ready", 0.5, act_h=100), None)
check("new lane clock reaches its own boundary", lane(ra, "Ready", 2.0, act_h=100)[0], "ready-assigned")
check("unknown lane-entry time fails closed", lane(ra, "Ready", None, act_h=100), None)
check("linked open PR: no issue reminder", lane(ra, "Ready", 10, linked=True), None)
check("linked open PR: no Blocked reminder either", lane(bh, "Blocked", 10, linked=True), None)
check("leaving Blocked stops needs-human reminder", lane(bh, "Ready", 10), None)
check("losing needs-human stops Blocked reminder", lane(issue(["mindfazer"], False), "Blocked", 10), None)
check("closed or other lane: no reminder", lane(ra, "Backlog", 10), None)
check("Ready assigned only to the owner: nobody", lane(issue(["hgosalia"], False), "Ready", 10), None)
check("no-chief Ready: no reminder", lane(issue(["mindfazer"], False, ["no-chief"]), "Ready", 10), None)
check("no-chief Blocked needs-human: no reminder", lane(issue([], False, ["needs-human", "no-chief"]), "Blocked", 10), None)
check("unassigned text asks both agents who can take it",
      all(x in n.lane_nudge_text("ready-unassigned", ["mindfazer", "VetchTheSpy"], 4) for x in ("@mindfazer", "@VetchTheSpy", "who can take it")), True)
check("blocked text tags the owner for input or action",
      "@hgosalia" in n.lane_nudge_text("blocked-needs-human", ["hgosalia"], 7), True)
ready_body = n.lane_nudge_text("ready-assigned", ["mindfazer"], 2, True)
check("branchless Ready text keeps the complete stable prefix",
      ready_body.startswith(n.MARK + "\nNo branch or PR yet after about 2 hours. @mindfazer, start"), True)
for kind, logins in (("ready-assigned", ["mindfazer"]),
                     ("ready-unassigned", ["mindfazer", "VetchTheSpy"]),
                     ("blocked-needs-human", ["hgosalia"])):
    body = n.lane_nudge_text(kind, logins, 6)
    bot = "admiral-worlock[bot]"
    receipt = dict(user={"login": bot}, created_at="2026-12-06T10:30:00Z", body=body)
    check(f"{kind} receipt is visible to repeat cooldown", n.last_nudge([receipt], bot), ago(1.5))

# Exercise the whole nudge run with inert offline fixtures before any posting.
from unittest.mock import patch
import subprocess


label_posts = []
comment_bodies = []
def run_nudges(ready_result, pr_token="pr-fixture-token", blocked_result=None, linked=(), extra_issues=(), comments_map=None):
    old = n.parse_ts("2020-01-01T12:00:00Z")
    def members(_repo, lane="Ready"):
        result = ready_result if lane == "Ready" else (blocked_result or {})
        if isinstance(result, Exception):
            raise result
        if callable(result):
            result = result(_repo)
        return {node: old for node in result} if isinstance(result, (set, list)) else result
    posts = []
    label_posts.clear(); comment_bodies.clear()
    def items(path):
        m = re.search(r"/issues/(\d+)/comments", path)
        if m:
            return (comments_map or {}).get(int(m.group(1)), [])
        if "/branches?" in path:
            return [{"name": "fix/issue-20-fixture"}]
        if "/issues?" in path:
            base = [dict(issue(["mindfazer"], False), number=num, node_id=f"I_{num}", created_at="2020-01-01T12:00:00Z") for num in (10, 11, 20)]
            return base + [dict(it, created_at="2020-01-01T12:00:00Z") for it in extra_issues]
        if "/pulls?" in path:
            return [dict(pr, number=30, head={"repo": {"full_name": repo}}, created_at="2020-01-01T12:00:00Z")]
        return []
    def writes(args, *, capture_output, text, errors=None, env):
        assert args[:4] == ["gh", "api", "-X", "POST"]
        if args[4].endswith("/labels"):
            label_posts.append((args[4], args[5:]))
            return subprocess.CompletedProcess(args, 0, "{}", "")
        assert args[5] == "--include"
        posts.append((args[4], env.get("GH_TOKEN"), "PR_NUDGE_TOKEN" in env))
        comment_bodies.append((args[4], args[7] if len(args) > 7 else ""))
        return subprocess.CompletedProcess(args, 0, "{}", "")
    env = {"REPO": repo, "INSTINCT_LOGIN": "mindfazer", "MUSE_LOGIN": "VetchTheSpy", "GH_TOKEN": "shared-fixture-token"}
    if pr_token is not None:
        env["PR_NUDGE_TOKEN"] = pr_token
    with patch.dict(n.os.environ, env, clear=True), patch.object(n, "api_list", items), patch.object(n.subprocess, "run", writes), patch.object(n, "lane_members", members), patch.object(n, "has_open_linked_pr", lambda _r, num: num in linked), patch.object(n.sys, "argv", ["test"]):
        n.main()
    return posts

posts = run_nudges(lambda _: {"I_10"})
check("only actual Ready branchless items post", [p for p, _, _ in posts], [f"repos/{repo}/issues/{i}/comments" for i in (10,20,30)])
check("issue posts keep the shared token, only the PR post uses the dedicated token", [t for _, t, _ in posts], ["shared-fixture-token", "shared-fixture-token", "pr-fixture-token"])
check("dedicated token name reaches no child environment", [flag for _, _, flag in posts], [False, False, False])
check("unverified board makes zero lane posts, keeps PR and branched nudges", [p for p, _, _ in run_nudges(ValueError("incomplete"))], [f"repos/{repo}/issues/{i}/comments" for i in (20,30)])
check("partial board read (Blocked fails) also sends no lane posts", [p for p, _, _ in run_nudges({"I_10"}, blocked_result=ValueError("partial"), extra_issues=(dict(issue(["mindfazer"], False, ["needs-human"]), number=41, node_id="I_41"),))], [f"repos/{repo}/issues/{i}/comments" for i in (20,30)])
check("linked open PR: no issue lane post, PR reminder unchanged", [p for p, _, _ in run_nudges({"I_10"}, linked={10})], [f"repos/{repo}/issues/{i}/comments" for i in (20,30)])
# Issue 20 has a branch and is in neither Ready nor Blocked; with PR 30 as
# its open linked (closing) PR it is the branched issue in Review case. It
# stays quiet on the ordinary path while PR 30 keeps its normal reminder.
check("branched issue in Review with linked PR: issue quiet, PR reminder unchanged", [p for p, _, _ in run_nudges({"I_10"}, linked={20})], [f"repos/{repo}/issues/{i}/comments" for i in (10,30)])
unassigned = dict(issue([], False), number=40, node_id="I_40")
blocked_human = dict(issue(["mindfazer"], False, ["needs-human"]), number=41, node_id="I_41")
check("Ready unassigned and Blocked needs-human lane posts go out",
      [p for p, _, _ in run_nudges({"I_10", "I_40"}, blocked_result={"I_41"}, extra_issues=(unassigned, blocked_human))],
      [f"repos/{repo}/issues/{i}/comments" for i in (10, 20, 40, 41, 30)])
check("leaving Blocked stops the needs-human reminder",
      [p for p, _, _ in run_nudges({"I_10"}, blocked_result=set(), extra_issues=(blocked_human,))],
      [f"repos/{repo}/issues/{i}/comments" for i in (10, 20, 30)])
check("losing needs-human in Blocked stops the reminder",
      [p for p, _, _ in run_nudges({"I_10"}, blocked_result={"I_41"}, extra_issues=(dict(blocked_human, labels=[]),))],
      [f"repos/{repo}/issues/{i}/comments" for i in (10, 20, 30)])
check("no-chief stops every lane reminder",
      [p for p, _, _ in run_nudges({"I_40"}, blocked_result={"I_41"}, extra_issues=(dict(unassigned, labels=[{"name": "no-chief"}]), dict(blocked_human, labels=[{"name": "needs-human"}, {"name": "no-chief"}])))],
      [f"repos/{repo}/issues/{i}/comments" for i in (20, 30)])
# sweepr #126 replay (#809): the owner is named in Action Items in each form,
# so the issue gains needs-human and no agent reminder goes out; once Blocked
# with the label, the reminder addresses the owner instead.
mac_issue = dict(issue(["mindfazer"], False), number=126, node_id="I_126",
                 user={"login": "hgosalia"}, body="Run the Mac steps.\n\n## Action Items\n- [ ] @mindfazer: report back.")
mac_comments = [
    {"user": {"login": "VetchTheSpy"}, "created_at": "2020-01-01T13:00:00Z",
     "body": "## Action Items\n- [ ] Boss (@hgosalia): run the Mac steps and reply."},
    {"user": {"login": "mindfazer"}, "created_at": "2020-01-01T14:00:00Z",
     "body": "## Action Items\n- [ ] Boss: run the Mac steps and reply."},
    {"user": {"login": "mindfazer"}, "created_at": "2020-01-01T15:00:00Z",
     "body": "No branch yet.\n\n## Action Items\n- [ ] The Boss: run the Mac steps and reply."},
]
posts126 = run_nudges({"I_126"}, extra_issues=(mac_issue,), comments_map={126: mac_comments})
check("sweepr #126 shape: needs-human added", label_posts,
      [(f"repos/{repo}/issues/126/labels", ["-f", "labels[]=needs-human"])])
check("sweepr #126 shape: no agent reminder while waiting on the owner",
      f"repos/{repo}/issues/126/comments" in [p for p, _, _ in posts126], False)
labelled126 = dict(mac_issue, labels=[{"name": "needs-human"}])
run_nudges(set(), blocked_result={"I_126"}, extra_issues=(labelled126,), comments_map={126: mac_comments})
check("sweepr #126 shape: label already on is never re-added or removed", label_posts, [])
body126 = [b for path, b in comment_bodies if path.endswith("/issues/126/comments")]
check("sweepr #126 shape: Blocked reminder addresses the owner, not the agent",
      len(body126) == 1 and "@hgosalia" in body126[0] and "@mindfazer" not in body126[0], True)
priority_issue = dict(issue(["mindfazer"], False), number=127, node_id="I_127",
                      user={"login": "mindfazer"}, body="## Action Items\n- [ ] The Boss: priority call.")
posts127 = run_nudges({"I_127"}, extra_issues=(priority_issue,))
check("priority-only owner line: no label", label_posts, [])
check("priority-only owner line: agent reminder still goes out",
      f"repos/{repo}/issues/127/comments" in [p for p, _, _ in posts127], True)
check("missing dedicated token: PR post fails closed, issue posts still go out on the shared token", [(p, t) for p, t, _ in run_nudges(lambda _: {"I_10"}, pr_token=None)], [(f"repos/{repo}/issues/{i}/comments", "shared-fixture-token") for i in (10,20)])
check("empty dedicated token: no fallback to the shared token", [p for p, _, _ in run_nudges(lambda _: {"I_10"}, pr_token="")], [f"repos/{repo}/issues/{i}/comments" for i in (10,20)])
# Actual child environments: the dedicated token is stripped from every
# child and reaches gh only as GH_TOKEN for the PR post call.
child_envs = []
def fake_run(args, capture_output, text, errors=None, env=None):
    child_envs.append(dict(env or {}))
    return subprocess.CompletedProcess(args, 0, "{}", "")
with patch.dict(n.os.environ, {"GH_TOKEN": "shared-fixture-token", "PR_NUDGE_TOKEN": "pr-fixture-token"}, clear=True), patch.object(n.subprocess, "run", fake_run):
    n.gh(["api", "repos/x/y/issues?state=open"])  # read
    check("issue POST delivered on the shared token", n.post_nudge("x/y", 10, "body", False), (True, None))
    check("PR POST delivered on the dedicated token", n.post_nudge("x/y", 30, "body", True), (True, None))
check("read, issue POST and PR POST each spawn a child", len(child_envs), 3)
check("dedicated token stripped from every child environment", ["PR_NUDGE_TOKEN" in e for e in child_envs], [False, False, False])
check("child GH_TOKEN is shared for read and issue POST, dedicated only for PR POST", [e.get("GH_TOKEN") for e in child_envs], ["shared-fixture-token", "shared-fixture-token", "pr-fixture-token"])
child_envs.clear()
with patch.dict(n.os.environ, {"GH_TOKEN": "shared-fixture-token"}, clear=True), patch.object(n.subprocess, "run", fake_run):
    missing_result = n.post_nudge("x/y", 30, "body", True)
check("missing dedicated token: PR POST rejected before any child runs", (missing_result, child_envs), ((False, None), []))
# Workflow wiring: caller-repository scope, Pull requests write only, wired into
# the nudge step alone so conflicts and other consumers stay on the shared token.
workflow = (root / ".github/workflows/reusable-chief-sweep.yml").read_text()
mint = workflow[workflow.index("- id: chief-pr-nudge"):workflow.index("- uses: actions/checkout", workflow.index("- id: chief-pr-nudge"))]
check("dedicated mint has no target override, so it defaults to the caller repository", ("owner:" in mint, "repositories:" in mint), (False, False))
check("dedicated mint requests only Pull requests write", (mint.count("permission-"), "permission-pull-requests: write" in mint), (1, True))
check("dedicated token requests only Pull requests write", workflow.count("permission-pull-requests: write"), 1)
check("dedicated token is passed to the nudge step only", workflow.count("PR_NUDGE_TOKEN"), 1)
check("nudge step receives the dedicated token output", "PR_NUDGE_TOKEN: ${{ steps.chief-pr-nudge.outputs.token }}" in workflow, True)
# Keep the real delivery path to exercise subprocess error handling, but stub all I/O.
import contextlib
import io


def delivery(dry=False, failure_stdout="", launch_error=False):
    posts = []

    def items(path):
        if "/pulls?" in path:
            return [dict(pr, number=num, head={"repo": {"full_name": repo}}, created_at="2020-01-01T12:00:00Z") for num in (30, 31)]
        return []

    def post(args, *, capture_output, text, errors, env):
        assert args[:4] == ["gh", "api", "-X", "POST"]
        assert args[5] == "--include" and capture_output and text and errors == "replace"
        assert env.get("GH_TOKEN") == "pr-fixture-token" and "PR_NUDGE_TOKEN" not in env
        posts.append(args[4])
        if args[4].endswith("/30/comments"):
            if launch_error:
                raise OSError("PRIVATE_LAUNCH_ERROR")
            return subprocess.CompletedProcess(args, 1, failure_stdout, "gh: HTTP 403\nPRIVATE_FIXTURE_DATA\n::error::untrusted")
        return subprocess.CompletedProcess(args, 0, "{}", "")

    output = io.StringIO()
    argv = ["test", "--dry-run"] if dry else ["test"]
    with patch.dict(n.os.environ, {"REPO": repo, "INSTINCT_LOGIN": "mindfazer", "MUSE_LOGIN": "VetchTheSpy", "MAX_NUDGES": "1", "GH_TOKEN": "shared-fixture-token", "PR_NUDGE_TOKEN": "pr-fixture-token"}, clear=True), patch.object(n, "api_list", items), patch.object(n.subprocess, "run", post), patch.object(n.sys, "argv", argv), contextlib.redirect_stdout(output):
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
