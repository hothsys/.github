"""Tests for the issue lanes once status: labels are gone. No network."""
import importlib.util, pathlib, sys

root = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("chief_board", root / ".github/scripts/chief-board.py")
b = importlib.util.module_from_spec(spec)
spec.loader.exec_module(b)
fails = 0
def check(name, a, e):
    global fails
    if a == e: print("ok  ", name)
    else: print("FAIL", name, a, e); fails += 1
def issue(n=7, state="OPEN", assignees=0, labels=(), prs=(), body="x"):
    return {"number": n, "state": state, "body": body, "comments": {"nodes": []},
            "labels": {"nodes": [{"name": l} for l in labels]}, "assignees": {"totalCount": assignees},
            "closedByPullRequestsReferences": {"nodes": [{"state": s} for s in prs]}}

check("closed is Done", b.lane_for_issue(issue(state="CLOSED"), set()), "Done")
check("unassigned is Backlog", b.lane_for_issue(issue(), set()), "Backlog")
check("assigned is Ready", b.lane_for_issue(issue(assignees=1), set()), "Ready")
check("assigned with a pushed branch is In Progress", b.lane_for_issue(issue(assignees=1), {7}), "In Progress")
check("a branch with no assignee stays Backlog", b.lane_for_issue(issue(), {7}), "Backlog")
check("open linked PR is In Review", b.lane_for_issue(issue(assignees=1, prs=["OPEN"]), {7}), "In Review")
check("old status:ready label alone no longer moves a card", b.lane_for_issue(issue(labels=["status:ready"]), set()), "Backlog")
check("old status:in-progress label alone no longer moves a card", b.lane_for_issue(issue(labels=["status:in-progress"]), set()), "Backlog")
check("Boss action item is Blocked", b.lane_for_issue(issue(assignees=1, body="Why\n\n## Action Items\n- [ ] Boss (@hgosalia): decide"), set()), "Blocked")
sys.exit(1 if fails else 0)
