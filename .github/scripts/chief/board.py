#!/usr/bin/env python3
"""Admiral Worlock board sync. NO AI. Keeps the HothSys Operations board lanes equal to GitHub state.

Anti-flip (#403): a state file (CHIEF_BOARD_STATE, kept in the Actions cache) records per
card its lane, the lane before, when it last moved, an evidence hash and the day's moves.
A card re-moves only when its evidence changed; a move back to the previous lane also needs
a 60-minute cooldown; at 3 moves in 24 hours the card holds its lane and is flagged for the
digest. Moves into Blocked are never suppressed by the cap or cooldown: a needs-human
escalation always lands.
A missing state file (cache eviction) prints the reset flag so the digest shows it.

Human lane moves win (#485): when a card's board lane differs from the lane this script last
set while its evidence hash is unchanged, a person moved the card by hand. The pass holds
the card (logs "manual hold") until the issue state actually changes; no computed lane,
Blocked included, overrides a human move. A person can also force a lane explicitly by
commenting "@admiral-worlock lane <Lane>" on the issue: the latest human directive wins, and
"@admiral-worlock lane auto" (or "clear") hands the card back to the automation. Bot
comments and nudges never direct. After a state-file reset the first pass rewrites lanes
once, since no recorded lane exists to compare a human move against.

Adds a card for every open issue and PR in every non-archived org repo, then sets Status from state only:
  Done        issue closed, or PR merged or closed
  Blocked     needs the Boss: an open, non-draft PR that is approved and waits for his merge, or an open issue labelled needs-human, or an open issue whose latest
              non-empty Action Items block names him with an open item (empty blocks and our own nudges are skipped), or an assigned open issue that says
              "blocked by #N" or "depends on #N" while #N (same repo) is still an open issue or PR. Optional: used only when the board has a Blocked status.
  In Review   open PR, or open issue with an open linked (closing) PR
  In Progress open issue that is assigned and has a pushed branch named type/issue-N-...
  Ready       open issue with an assignee and a spec signal (#444): opened by the owner, or a human
              other than the assignee has commented (bot comments and nudges excluded)
  Backlog     any other open issue
Writes only when a card differs. It never edits labels, issues or PRs.
Environment: GH_TOKEN (App token, Organization Projects: read and write), ORG (hothsys),
PROJECT_NUMBER (2), SKIP_REPOS (demo-repository,starter-template). Flag: --dry-run
"""

import hashlib
import json
import os
import re
import subprocess
import sys
import time

DRY = "--dry-run" in sys.argv
BRANCH = re.compile(r"^[a-z]+/(?:#|issue-)?(\d+)-")


def gql(query, **v):
    cmd = ["gh", "api", "graphql", "-f", "query=" + query]
    for k, val in v.items():
        cmd += ["-F" if isinstance(val, int) else "-f", f"{k}={val}"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[:400])
    out = json.loads(r.stdout)
    if out.get("errors"):
        raise RuntimeError(json.dumps(out["errors"])[:400])
    return out["data"]


BOSS = os.environ.get("BOSS_LOGIN", "hgosalia")
STATE = os.environ.get("CHIEF_BOARD_STATE", "/tmp/chief-board-state.json")
COOLDOWN = 3600  # a move back to the previous lane waits this long
FLIP_CAP = 3  # lane moves per 24h before the card holds its lane
FLIP_WINDOW = 86400


def load_state():
    try:
        with open(STATE) as f:
            return json.load(f), False
    except Exception:
        return {"cards": {}, "flags": []}, True


def save_state(state):
    try:
        with open(STATE, "w") as f:
            json.dump(state, f)
    except OSError as e:
        print(f"::warning::could not save board state: {e}")


def issue_evidence(issue, lane, branches):
    """Evidence hash for one issue card. Shared by the full pass and the
    single-item push path (#424) so both hash the same state the same way and
    the anti-flip records agree."""
    return hashlib.sha1(
        json.dumps(
            {
                "lane": lane,
                "state": issue["state"],
                "labels": sorted(lbl["name"] for lbl in issue["labels"]["nodes"]),
                "bodies": [issue.get("body")] + [c.get("body") for c in issue["comments"]["nodes"]],
                "assignees": issue["assignees"]["totalCount"],
                "prs": sorted(p["state"] for p in issue["closedByPullRequestsReferences"]["nodes"]),
                "branch": issue["number"] in branches,
            },
            sort_keys=True,
            default=str,
        ).encode()
    ).hexdigest()


def manual_hold(st, cur, ev):
    """True when the board shows a lane this script did not set while the card's evidence is
    unchanged: a person moved the card by hand, and the human wins until the state actually
    changes (#485). Checked before should_move, so even a Blocked verdict yields."""
    return st is not None and cur != st.get("lane") and st.get("evidence") == ev


def should_move(st, cur, target, h, now):
    """(verdict) for a card whose board lane differs from the computed one.
    Blocked moves always land: the cap and cooldown never suppress a needs-human
    escalation, only lane churn. A manual hold (manual_hold) is checked before this and
    still wins."""
    if st is None:
        return "move"
    if target == "Blocked":
        return "move"
    flips = [t for t in st.get("flips", []) if now - t < FLIP_WINDOW]
    if len(flips) >= FLIP_CAP:
        return "flip-cap"
    if target == st.get("prev") and now - st.get("moved_at", 0) < COOLDOWN:
        return "cooldown"
    if st.get("evidence") == h and target in (st.get("lane"), st.get("prev")):
        return "no-new-evidence"
    return "move"


NUDGE_MARK = "admiral-worlock-nudge"

LANE_OVERRIDE_RE = re.compile(
    r"(?i)@admiral-worlock\s+lane[:\s]+"
    r"(backlog|ready|blocked|done|in[ -]progress|in[ -]review|auto|clear)\b"
)
LANE_BY_WORD = {
    "backlog": "Backlog",
    "ready": "Ready",
    "blocked": "Blocked",
    "done": "Done",
    "in progress": "In Progress",
    "in-progress": "In Progress",
    "in review": "In Review",
    "in-review": "In Review",
}


def lane_override(comments):
    """The lane a human last forced with '@admiral-worlock lane <Lane>', or None when the
    latest directive is 'auto'/'clear' or there is none (#485). Bot comments and nudges
    never direct."""
    forced = None
    for c in comments:
        login = (c.get("author") or {}).get("login") or ""
        body = c.get("body") or ""
        if not login or login.endswith("[bot]") or NUDGE_MARK in body:
            continue
        for m in LANE_OVERRIDE_RE.finditer(body):
            forced = LANE_BY_WORD.get(m.group(1).lower())
    return forced


def action_block(body):
    """Text of the last Action Items block in body, or None when there is no heading. A heading with nothing under it gives ''."""
    if not body:
        return None
    idx = body.lower().rfind("action item")
    if idx < 0:
        return None
    return "\n".join(body[idx:].splitlines()[1:]).strip()


PRIORITY_ONLY_RE = re.compile(
    r"(?i)^[\s\-*\[\]x]*(?:the\s+)?boss?\b[^:]*:\s*(?:set\s+(?:the\s+)?priority|(?:the\s+)?priority(?:\s+call)?)\W*$"
    r"|^[\s\-*\[\]x]*@hgosalia\s*:\s*(?:set\s+(?:the\s+)?priority|(?:the\s+)?priority(?:\s+call)?)\W*$"
)


def boss_line_is_open_item(line):
    """A line is an open Boss item when it names him, is not checked, and asks for more than a bare priority call.
    Priority is set on the board, so a line that only asks for it ('The Boss (@hgosalia): priority call.')
    does not park the issue in Blocked."""
    low = line.lower()
    if not ("the boss" in low or "@" + BOSS.lower() in low) or "[x]" in low:
        return False
    return not PRIORITY_ONLY_RE.match(line.strip())


def boss_has_action_item(bodies):
    """True when the latest non-empty Action Items block names the Boss as the owner of an open item.
    bodies run oldest to newest. A comment with no block, an empty block, or one of our own nudges says nothing
    about the Boss, so it does not clear an open item. A block that has content but no Boss item (for example
    'None') does clear it. A line that only asks for a priority call is not an open item."""
    for body in reversed(bodies):
        if not body or NUDGE_MARK in body:
            continue
        block = action_block(body)
        if not block:
            continue
        return any(boss_line_is_open_item(ln) for ln in block.splitlines())
    return False


BLOCKED_BY_RE = re.compile(r"(?i)\bblocked[\s-]*by\s+#(\d+)|\bdepends?\s+on\s+#(\d+)")


def open_blockers(issue, open_nums):
    """Numbers named by 'blocked by #N' or 'depends on #N' (same repo) that are still open as an issue or PR."""
    found = set()
    for body in [issue.get("body")] + [c.get("body") for c in issue["comments"]["nodes"]]:
        if not body or NUDGE_MARK in body:
            continue
        for m in BLOCKED_BY_RE.finditer(body):
            n = int(m.group(1) or m.group(2))
            if n != issue["number"] and n in open_nums:
                found.add(n)
    return found


def has_spec_signal(issue):
    """Ready needs more than assignment (#444): the owner filed the issue, or at least one
    human other than the assignee has commented. Bot comments and nudges do not count."""
    if (issue.get("author") or {}).get("login") == BOSS:
        return True
    assignees = {a["login"] for a in issue["assignees"].get("nodes", [])}
    for c in issue["comments"]["nodes"]:
        login = (c.get("author") or {}).get("login") or ""
        if not login or login.endswith("[bot]") or login in assignees:
            continue
        if NUDGE_MARK in (c.get("body") or ""):
            continue
        return True
    return False


def lane_for_issue(issue, branches, open_nums=frozenset()):
    if issue["state"] != "OPEN":
        return "Done"
    bodies = [issue.get("body")] + [c.get("body") for c in issue["comments"]["nodes"]]
    override = lane_override(issue["comments"]["nodes"])
    if override:
        return override
    names = {lbl["name"] for lbl in issue["labels"]["nodes"]}
    if "digest" not in names and ("needs-human" in names or boss_has_action_item(bodies)):
        return "Blocked"
    if issue["assignees"]["totalCount"] > 0 and open_blockers(issue, open_nums):
        return "Blocked"
    if any(p["state"] == "OPEN" for p in issue["closedByPullRequestsReferences"]["nodes"]):
        return "In Review"
    assigned = issue["assignees"]["totalCount"] > 0
    if assigned and issue["number"] in branches:
        return "In Progress"
    if assigned:
        return "Ready" if has_spec_signal(issue) else "Backlog"
    return "Backlog"


def lane_for_pr(pr):
    if pr["state"] != "OPEN":
        return "Done"
    states = [r["state"] for r in pr["latestReviews"]["nodes"]]
    if not pr["isDraft"] and "APPROVED" in states and "CHANGES_REQUESTED" not in states:
        return "Blocked"
    return "In Review"


def paged(query, path, **v):
    after, nodes = None, []
    while True:
        d = gql(query, **v, **({"after": after} if after else {}))
        for k in path:
            d = d[k]
        nodes += d["nodes"]
        if not d["pageInfo"]["hasNextPage"]:
            return nodes
        after = d["pageInfo"]["endCursor"]


PROJ = """query($org:String!,$n:Int!){organization(login:$org){projectV2(number:$n){id
 field(name:"Status"){... on ProjectV2SingleSelectField{id options{id name}}}}}}"""
ITEMS = """query($org:String!,$n:Int!,$after:String){organization(login:$org){projectV2(number:$n){
 items(first:100,after:$after){pageInfo{hasNextPage endCursor} nodes{id
 status:fieldValueByName(name:"Status"){... on ProjectV2ItemFieldSingleSelectValue{name}}
 content{__typename ... on Issue{id state} ... on PullRequest{id state}}}}}}}"""
REPOS = """query($org:String!,$after:String){organization(login:$org){repositories(first:50,after:$after,isArchived:false){
 pageInfo{hasNextPage endCursor} nodes{name}}}}"""
REPO = """query($org:String!,$name:String!){repository(owner:$org,name:$name){
 refs(refPrefix:"refs/heads/",first:100){nodes{name}}
 issues(states:OPEN,first:100){nodes{id number state body author{login} comments(last:20){nodes{body author{login}}} assignees(first:10){totalCount nodes{login}} labels(first:30){nodes{name}}
  closedByPullRequestsReferences(first:10,includeClosedPrs:false){nodes{state}}}}
 pullRequests(states:OPEN,first:100){nodes{id number state isDraft latestReviews(first:10){nodes{state}}}}}}"""
ADD = (
    """mutation($p:ID!,$c:ID!){addProjectV2ItemById(input:{projectId:$p,contentId:$c}){item{id}}}"""
)
SET = """mutation($p:ID!,$i:ID!,$f:ID!,$o:String!){updateProjectV2ItemFieldValue(input:{projectId:$p,itemId:$i,
 fieldId:$f,value:{singleSelectOptionId:$o}}){projectV2Item{id}}}"""


def main():
    org, num = os.environ.get("ORG", "hothsys"), int(os.environ.get("PROJECT_NUMBER", "2"))
    p = gql(PROJ, org=org, n=num)["organization"]["projectV2"]
    pid, fid = p["id"], p["field"]["id"]
    opts = {o["name"]: o["id"] for o in p["field"]["options"]}
    for need in ("Backlog", "Ready", "In Progress", "In Review", "Done"):
        if need not in opts:
            sys.exit(f"::error::Status option missing: {need}")
    if "Blocked" not in opts:
        print(
            "note: no Blocked status on the board, so items that need the Boss stay in their usual lane"
        )
    cards = {}  # content id -> (item id, current lane, content state)
    for it in paged(ITEMS, ["organization", "projectV2", "items"], org=org, n=num):
        c = it.get("content") or {}
        if c.get("id"):
            cards[c["id"]] = (it["id"], (it["status"] or {}).get("name"), c["state"])
    want = {}  # content id -> (label, lane)
    skip = set(os.environ.get("SKIP_REPOS", "demo-repository,starter-template").split(","))
    for r in paged(REPOS, ["organization", "repositories"], org=org):
        if r["name"] in skip:
            continue
        d = gql(REPO, org=org, name=r["name"])["repository"]
        branches = {int(m.group(1)) for b in d["refs"]["nodes"] if (m := BRANCH.match(b["name"]))}
        open_nums = {i["number"] for i in d["issues"]["nodes"]} | {
            pr["number"] for pr in d["pullRequests"]["nodes"]
        }
        for i in d["issues"]["nodes"]:
            lane = lane_for_issue(i, branches, open_nums)
            ev = issue_evidence(i, lane, branches)
            want[i["id"]] = (f"{r['name']}#{i['number']}", lane, ev)
        for pr in d["pullRequests"]["nodes"]:
            lane = lane_for_pr(pr)
            ev = hashlib.sha1(
                json.dumps(
                    {
                        "lane": lane,
                        "state": pr["state"],
                        "draft": pr["isDraft"],
                        "reviews": sorted(r["state"] for r in pr["latestReviews"]["nodes"]),
                    },
                    sort_keys=True,
                ).encode()
            ).hexdigest()
            want[pr["id"]] = (f"{r['name']}#{pr['number']} (PR)", lane, ev)
    # cards whose item has closed or merged since: Done
    for cid, (item, _lane, state) in cards.items():
        if cid not in want and state != "OPEN":
            want[cid] = (item, "Done", "closed")
    if "Blocked" not in opts:
        want = {
            c: (
                item_label,
                "In Review"
                if lane == "Blocked" and item_label.endswith("(PR)")
                else ("Ready" if lane == "Blocked" else lane),
                ev,
            )
            for c, (item_label, lane, ev) in want.items()
        }
    state, reset = load_state()
    now = int(time.time())
    if reset:
        print(
            "FLAG board-state-reset: card history missing (cache eviction); cooldowns and flip counts start fresh"
        )
        state["flags"].append({"at": now, "kind": "board-state-reset"})
    held = added = moved = 0
    for cid, (label, lane, ev) in want.items():
        st = state["cards"].get(cid)
        if cid in cards:
            item, cur, _ = cards[cid]
            if cur == lane:
                if st is not None:
                    st["evidence"] = ev
                else:
                    state["cards"][cid] = {
                        "lane": lane,
                        "prev": None,
                        "moved_at": 0,
                        "evidence": ev,
                        "flips": [],
                    }
                continue
            if manual_hold(st, cur, ev):
                held += 1
                print(
                    f"hold {label}: manual lane move to {cur} wins"
                    " while the card's state is unchanged"
                )
                continue
            verdict = should_move(st, cur, lane, ev, now)
            if verdict != "move":
                held += 1
                print(f"hold {label}: {cur} -> {lane} ({verdict})")
                if verdict == "flip-cap":
                    print(f"FLAG flip-cap {label}: 3 moves in 24 hours, holding {cur}")
                    state["flags"].append({"at": now, "kind": "flip-cap", "card": label})
                continue
            action = f"move {label}: {cur} -> {lane}"
            prev = cur
            flips = (
                ([t for t in st.get("flips", []) if now - t < FLIP_WINDOW] + [now]) if st else [now]
            )
            state["cards"][cid] = {
                "lane": lane,
                "prev": prev,
                "moved_at": now,
                "evidence": ev,
                "flips": flips,
            }
        else:
            item, action = None, f"add {label} -> {lane}"
            state["cards"][cid] = {
                "lane": lane,
                "prev": None,
                "moved_at": now,
                "evidence": ev,
                "flips": [],
            }
        print(action)
        if DRY:
            continue
        if item is None:
            item = gql(ADD, p=pid, c=cid)["addProjectV2ItemById"]["item"]["id"]
            added += 1
        else:
            moved += 1
        gql(SET, p=pid, i=item, f=fid, o=opts[lane])
    state["flags"] = state["flags"][-50:]
    if not DRY:
        save_state(state)
    print(
        f"board sync done: {added} added, {moved} moved, {held} held, {len(want)} tracked"
        + (" (dry run)" if DRY else "")
    )


def run():
    try:
        main()
    except RuntimeError as e:
        print(f"::error::board sync failed: {e}")
        sys.exit(1)


if __name__ == "__main__":
    run()
