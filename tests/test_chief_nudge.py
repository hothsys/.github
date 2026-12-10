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
sys.exit(1 if fails else 0)
