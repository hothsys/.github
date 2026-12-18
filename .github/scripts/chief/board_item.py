#!/usr/bin/env python3
"""Admiral Worlock board item sync. NO AI. Moves ONE card on the HothSys Operations
board after a push to a type/issue-N-... branch (#424).

v1 scope: the only signal a branch push carries is "a type/issue-N branch now
exists", so this path can only newly qualify a card for In Progress. Every other
lane stays with the 15-minute full pass (chief-board.py). This is never a
force-move: the lane decision (chief_board.lane_for_issue), the evidence hash
(chief_board.issue_evidence), the anti-flip verdict (chief_board.should_move) and the
manual-hold check (chief_board.manual_hold) are the same functions the full pass calls,
against the same state file, so the two writers cannot drift.

Environment: GH_TOKEN (App token, Organization Projects: read and write),
ORG (hothsys), PROJECT_NUMBER (2), CHIEF_BOARD_STATE. Flag: --dry-run
"""

import argparse
import importlib.util
import os
import pathlib
import sys
import time

spec = importlib.util.spec_from_file_location(
    "chief_board", pathlib.Path(__file__).with_name("board.py")
)
board = importlib.util.module_from_spec(spec)
spec.loader.exec_module(board)

REPO_VISIBILITY = (
    """query($org:String!,$name:String!){repository(owner:$org,name:$name){visibility}}"""
)

ISSUE = """query($org:String!,$name:String!,$n:Int!){repository(owner:$org,name:$name){
 refs(refPrefix:"refs/heads/",first:100){nodes{name}}
 issue(number:$n){id number state body author{login} comments(last:20){nodes{body createdAt author{login __typename}}} assignees(first:10){totalCount nodes{login}}
  labels(first:30){nodes{name}}
  closedByPullRequestsReferences(first:10,includeClosedPrs:false){nodes{state}}}
 issues(states:OPEN,first:100){nodes{number}}
 pullRequests(states:OPEN,first:100){nodes{number}}}}"""


def applies_to(lane):
    """v1: a branch push can only newly qualify a card for In Progress."""
    return lane == "In Progress"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True, help="owner/name")
    ap.add_argument("--issue", type=int, required=True)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    owner, name = a.repo.split("/", 1)
    num = int(os.environ.get("PROJECT_NUMBER", "2"))
    repository = board.gql(REPO_VISIBILITY, org=owner, name=name).get("repository") or {}
    if repository.get("visibility") != "PUBLIC":
        print("Skipping board sync: repository is not confirmed public.")
        return
    d = board.gql(ISSUE, org=owner, name=name, n=a.issue)["repository"]
    issue = d["issue"]
    if issue is None:
        sys.exit(f"::error::issue #{a.issue} not found in {a.repo}")
    branches = {int(m.group(1)) for b in d["refs"]["nodes"] if (m := board.BRANCH.match(b["name"]))}
    open_nums = {i["number"] for i in d["issues"]["nodes"]} | {
        pr["number"] for pr in d["pullRequests"]["nodes"]
    }
    label = f"{name}#{a.issue}"
    p = board.gql(board.PROJ, org=owner, n=num)["organization"]["projectV2"]
    pid, fid = p["id"], p["field"]["id"]
    opts = {o["name"]: o["id"] for o in p["field"]["options"]}
    item = None
    cur = None
    observed = None
    for it in board.paged(board.ITEMS, ["organization", "projectV2", "items"], org=owner, n=num):
        c = it.get("content") or {}
        if c.get("id") == issue["id"]:
            observed = it.get("status")
            item, cur = it["id"], (observed or {}).get("name")
            break
    lane = board.owner_aware_lane(issue, branches, open_nums, pid, cur, label)
    if not applies_to(lane):
        print(f"{label}: lane is {lane}; the push path only advances to In Progress")
        return
    ev = board.issue_evidence(issue, lane, branches)
    if lane not in opts:
        sys.exit(f"::error::Status option missing: {lane}")
    state, reset = board.load_state()
    now = int(time.time())
    if reset:
        print(
            "FLAG board-state-reset: card history missing (cache eviction);"
            " cooldowns and flip counts start fresh"
        )
        state["flags"].append({"at": now, "kind": "board-state-reset"})
    if cur == lane:
        print(f"{label}: already {lane}")
        st = state["cards"].get(issue["id"])
        if st is not None:
            st["evidence"] = ev
        else:
            state["cards"][issue["id"]] = {
                "lane": lane,
                "prev": None,
                "moved_at": 0,
                "evidence": ev,
                "flips": [],
            }
    else:
        st = state["cards"].get(issue["id"])
        if board.manual_hold(st, cur, ev):
            print(
                f"hold {label}: manual lane move to {cur} wins while the card's state is unchanged"
            )
            if not a.dry_run:
                board.save_state(state)
            print(f"board item sync done for {label}" + (" (dry run)" if a.dry_run else ""))
            return
        verdict = board.should_move(st, cur, lane, ev, now)
        if verdict != "move":
            print(f"hold {label}: {cur} -> {lane} ({verdict})")
            if verdict == "flip-cap":
                print(f"FLAG flip-cap {label}: 3 moves in 24 hours, holding {cur}")
                state["flags"].append({"at": now, "kind": "flip-cap", "card": label})
        else:
            if item is not None and not a.dry_run and board.status_changed(item, observed, label):
                return
            print(f"{'add' if item is None else 'move'} {label}: {cur} -> {lane}")
            st = state["cards"].get(issue["id"])
            flips = (
                ([t for t in st.get("flips", []) if now - t < board.FLIP_WINDOW] + [now])
                if st
                else [now]
            )
            state["cards"][issue["id"]] = {
                "lane": lane,
                "prev": cur,
                "moved_at": now,
                "evidence": ev,
                "flips": flips,
            }
            if not a.dry_run:
                if item is None:
                    item = board.gql(board.ADD, p=pid, c=issue["id"])["addProjectV2ItemById"][
                        "item"
                    ]["id"]
                board.gql(board.SET, p=pid, i=item, f=fid, o=opts[lane])
    if not a.dry_run:
        board.save_state(state)
    print(f"board item sync done for {label}" + (" (dry run)" if a.dry_run else ""))


def run():
    try:
        main()
    except RuntimeError as e:
        print(f"::error::board item sync failed: {e}")
        sys.exit(1)


if __name__ == "__main__":
    run()
