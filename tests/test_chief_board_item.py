"""Tests for the single-item push path (#424). No network."""

import importlib.util
import pathlib
import sys
from unittest.mock import patch

root = pathlib.Path(__file__).resolve().parent.parent


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m
    spec.loader.exec_module(m)
    return m


b = load("chief_board", root / ".github/scripts/chief/board.py")
bi = load("chief_board_item", root / ".github/scripts/chief/board_item.py")

fails = 0


def check(name, a, e):
    global fails
    if a == e:
        print("ok  ", name)
    else:
        print("FAIL", name, a, e)
        fails += 1


def issue(n=7, state="OPEN", assignees=1, labels=(), prs=(), body="x", comments=()):
    logins = ["mindfazer"] * assignees if isinstance(assignees, int) else list(assignees)
    return {
        "number": n,
        "state": state,
        "body": body,
        "author": {"login": "VetchTheSpy"},
        "comments": {
            "nodes": [{"body": c, "author": {"login": "VetchTheSpy", "__typename": "User"}} for c in comments]
        },
        "labels": {"nodes": [{"name": lbl} for lbl in labels]},
        "assignees": {"totalCount": len(logins), "nodes": [{"login": lg} for lg in logins]},
        "closedByPullRequestsReferences": {"nodes": [{"state": s} for s in prs]},
    }


# v1 scope: only In Progress can come out of a branch push.
check("In Progress applies", bi.applies_to("In Progress"), True)
for lane in ("Ready", "Backlog", "In Review", "Blocked", "Done"):
    check(f"{lane} stays with the cadence pass", bi.applies_to(lane), False)

# The lane decision is the shared one: assigned issue + pushed branch qualifies.
check(
    "assigned issue with its branch computes In Progress",
    bi.board.lane_for_issue(issue(), {7}),
    "In Progress",
)
check(
    "same issue without the branch, with a spec signal, stays Ready",
    bi.board.lane_for_issue(issue(comments=("noted",)), set()),
    "Ready",
)
check(
    "a branch on an unassigned issue stays Backlog, no move",
    bi.applies_to(bi.board.lane_for_issue(issue(assignees=0), {7})),
    False,
)

# Drift guard: the item path and the full pass hash identical state identically.
i = issue(labels=["bug"], comments=("one", "two"))
for lane in ("Ready", "In Progress"):
    check(
        f"evidence hash matches the full pass ({lane})",
        bi.board.issue_evidence(i, lane, {7}),
        b.issue_evidence(i, lane, {7}),
    )

# Anti-flip verdict is the shared one: a fresh card moves, a churning card holds.
check("a fresh card moves", bi.board.should_move(None, "Ready", "In Progress", "h", 1), "move")
check(
    "an immediate move back cools down",
    bi.board.should_move(
        {"lane": "Ready", "prev": "In Progress", "moved_at": 90, "evidence": "x", "flips": [90]},
        "Ready",
        "In Progress",
        "y",
        100,
    ),
    "cooldown",
)

# #521: the real push entry point shares the owner-unblock rule, with no cache.
project = "operations"
move = {"createdAt": "2026-12-11T17:28:46Z", "project": {"id": project},
        "actor": {"login": "hgosalia", "__typename": "User"},
        "previousStatus": "Blocked", "status": "Ready"}
item = issue(assignees=1, body="## Action Items\n- @hgosalia: choose required or advisory",
             comments=("Advisory only",))
item["id"] = "issue-373"
item["comments"]["nodes"][0]["createdAt"] = "2026-12-11T17:28:38Z"
status = {"name": "Ready", "updatedAt": move["createdAt"]}

def push_result(events, final_status=status):
    writes = []
    def fake_gql(query, **variables):
        if query == bi.REPO_VISIBILITY:
            return {"repository": {"visibility": "PUBLIC"}}
        if query == bi.ISSUE:
            return {"repository": {"refs": {"nodes": [{"name": "fix/issue-7-test"}]},
                                   "issue": item, "issues": {"nodes": []},
                                   "pullRequests": {"nodes": []}}}
        if query == bi.board.PROJ:
            return {"organization": {"projectV2": {"id": project, "field": {"id": "status",
                      "options": [{"name": "In Progress", "id": "progress"}]}}}}
        if query == bi.board.OWNER_HISTORY:
            return {"node": {"timelineItems": {"nodes": events, "pageInfo": {"hasPreviousPage": False}}}}
        if query == bi.board.STATUS_NOW:
            return {"node": {"status": final_status}}
        if query == bi.board.SET:
            writes.append(variables["o"])
            return {}
        raise AssertionError("unexpected query")
    with (patch.object(bi.board, "gql", fake_gql),
          patch.object(bi.board, "paged", return_value=[{"id": "item", "status": status,
                     "content": {"id": item["id"]}}]),
          patch.object(bi.board, "load_state", return_value=({"cards": {}, "flags": []}, True)),
          patch.object(bi.board, "save_state"),
          patch.object(sys, "argv", ["board-item", "--repo", "hothsys/.github", "--issue", "7"])):
        bi.main()
    return writes

check("push progresses through the owner unblock", push_result([move]), ["progress"])
check("push cannot re-block an ordinary issue", push_result([]), [])
check("push cannot overwrite a concurrent lane change", push_result([move], {"name": "Blocked", "updatedAt": "later"}), [])

if fails:
    sys.exit(1)
print("all board item tests passed")
