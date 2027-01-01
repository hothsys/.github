#!/usr/bin/env python3
"""Admiral Worlock board sync. NO AI. Keeps the HothSys Operations board lanes equal to GitHub state.

Anti-flip (#403): a state file (CHIEF_BOARD_STATE, kept in the Actions cache) records per
card its lane, the lane before, when it last moved, an evidence hash and the day's moves.
A card re-moves only when its evidence changed; a move back to the previous lane also needs
a 60-minute cooldown; at 3 moves in 24 hours the card holds its lane and is flagged for the
digest. Moves into Blocked are never suppressed by the cap or cooldown: a needs-human
escalation always lands.
An explicit owner unblock supersedes the Blocked calculation below.
A missing state file (cache eviction) prints the reset flag so the digest shows it.

Human lane moves win (#485): when a card's board lane differs from the lane this script last
set while its evidence hash is unchanged, a person moved the card by hand. The pass holds
the card (logs "manual hold") until the issue state actually changes; no computed lane,
Blocked included, overrides a human move. A person can also force a lane explicitly by
commenting "@admiral-worlock lane <Lane>" on the issue, or a plain phrase from the fixed
list ("@admiral-worlock move to <lane>", "@admiral-worlock move this to <lane>", exact
as the comment's first line, matching plain_commands and the workflow routing): the
latest human directive wins, and "@admiral-worlock lane auto" (or "clear") hands the card
back to the automation. Quoted directives never count. Bot
comments and nudges never direct. After a state-file reset the first pass rewrites lanes
once, since no recorded lane exists to compare a human move against.

Adds a card for every open issue and PR in every non-archived public org repo, then sets Status from state only:
  Done        issue closed, or PR merged or closed
  Blocked     needs the Boss: an open, non-draft PR whose current head is approved with green required
              checks and a verified human-merge route (#628), or an open issue labelled needs-human, or an open issue where a trusted
              Action Items block named him on an open item and he has not answered since (only his comment or thumbs-up clears it,
              never an agent's later block), or an assigned open issue that says
              "blocked by #N" or "depends on #N" while #N (same repo) is still an open issue or PR. Optional: used only when the board has a Blocked status.
  In Review   open PR, or open issue with an open linked (closing) PR
  In Progress open issue that is assigned and has a pushed branch named type/issue-N-...
  Ready       open issue with an assignee and a spec signal: owner-filed, a human comment
              from someone other than the assignee, or an authentic Admiral triage notice
              for a current assignee. Other bot comments and nudges do not count.
  Backlog     any other open issue
Explicit owner lane choices are read from the project timeline, independent of cached state.
An owner move from Blocked to Ready has special handling (#521).
It clears old blocking evidence, allows forward progress and flags new blockers
without re-blocking. It does not require a particular comment or reaction.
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
TRUSTED_LOGINS = {
    x.strip().lower()
    for x in os.environ.get("TRUSTED_LOGINS", f"{BOSS},mindfazer,VetchTheSpy").split(",")
    if x.strip()
}
STATE = os.environ.get("CHIEF_BOARD_STATE", "/tmp/chief-board-state.json")
COOLDOWN = 3600  # a move back to the previous lane waits this long
FLIP_CAP = 3  # lane moves per 24h before the card holds its lane
FLIP_WINDOW = 86400
# Begin with the incident this rule is meant to cover, not historical drags.
OWNER_UNBLOCK_SINCE = "2026-12-11T17:28:46Z"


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


PLAIN_LANE_PHRASES = {
    f"move{this} to {word}": lane
    for word, lane in LANE_BY_WORD.items()
    if word not in ("in-progress", "in-review")
    for this in ("", " this")
}
# Single spaces throughout, matching the workflow's startsWith routing.
PLAIN_LANE_RE = re.compile(
    r"(?i)^@admiral-worlock "
    r"(move(?: this)? to (?:backlog|ready|blocked|done|in[ -]progress|in[ -]review))\.?$"
)


def lane_override(comments):
    """The lane a human last forced with '@admiral-worlock lane <Lane>' or a plain
    phrase from PLAIN_LANE_PHRASES, or None when the latest directive is
    'auto'/'clear' or there is none (#485, #816). Bot comments, nudges, and
    quoted directives never direct."""
    forced = None
    for c in comments:
        login = (c.get("author") or {}).get("login") or ""
        body = c.get("body") or ""
        # Only trusted accounts direct. Bot comments never do, and a marker
        # quoted by a trusted human is just text.
        if login.lower() not in TRUSTED_LOGINS:
            continue
        for index, raw_line in enumerate(body.splitlines()):
            line = raw_line.strip()
            if line.startswith(">"):
                continue
            # Plain phrases count only as the first line, exactly as
            # written, so the board never moves a card the workflow did
            # not route to the plain-commands handler.
            plain = PLAIN_LANE_RE.match(raw_line.rstrip()) if index == 0 else None
            if plain:
                phrase = " ".join(plain.group(1).lower().replace("-", " ").split())
                forced = PLAIN_LANE_PHRASES[phrase]
                continue
            for m in LANE_OVERRIDE_RE.finditer(line):
                forced = LANE_BY_WORD.get(m.group(1).lower())
    return forced


def has_lane_directive(body):
    """True when a comment carries an unquoted lane directive, plain or exact.
    A plain phrase counts only as the first line, as in lane_override."""
    for index, raw_line in enumerate((body or "").splitlines()):
        line = raw_line.strip()
        if line.startswith(">"):
            continue
        if index == 0 and PLAIN_LANE_RE.match(raw_line.rstrip()):
            return True
        if LANE_OVERRIDE_RE.search(line):
            return True
    return False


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


BOSS_ACTOR_RE = re.compile(r"(?i)^[\s\-*\[\]x]*(?:the\s+)?boss\b[^:]*:")


def boss_line_is_open_item(line):
    """A line is an open Boss item when it names him, is not checked, and asks for more than a bare priority call.
    Priority is set on the board, so a line that only asks for it ('The Boss (@hgosalia): priority call.')
    does not park the issue in Blocked. 'Boss:', 'The Boss:' and '@hgosalia:' as the actor
    all name him the same way (#809; sweepr #126 used each form)."""
    low = line.lower()
    named = "the boss" in low or "@" + BOSS.lower() in low or BOSS_ACTOR_RE.match(line.strip())
    if not named or "[x]" in low:
        return False
    return not PRIORITY_ONLY_RE.match(line.strip())


UNBLOCK_MARK = "admiral-worlock-unblock"
# A Boss comment answers his open item, except an Admiral command other than the ready words
# (for example "@admiral-worlock lane auto" hands the card back to automation; it answers nothing).
ANSWER_COMMANDS = {"ready", "queued", "unblocked"}


def boss_comment_answers(body):
    words = (body or "").strip().split()
    if not words or not words[0].lower().startswith("@admiral-worlock"):
        return True
    return len(words) > 1 and words[1].lower().strip(".!,") in ANSWER_COMMANDS


def boss_answer(login, body):
    """True when this entry is the Boss's own answer: a comment he writes (not an Admiral command
    other than the ready words), or the Admiral's
    "Unblocked." posted for his thumbs-up (react.py marks it, and only the Admiral's login counts)."""
    who = (login or "").lower()
    if who == BOSS.lower():
        return boss_comment_answers(body)
    return who.removesuffix("[bot]") == "admiral-worlock" and UNBLOCK_MARK in (body or "")


def boss_has_action_item(entries):
    """True when a trusted account asked the Boss for something and he has not answered since.
    entries run oldest to newest as (login, body).
    - A trusted block naming the Boss on an open item opens the wait.
    - Only the Boss clears it: any later comment of his, or the Admiral's marked "Unblocked." for his
      thumbs-up. His own block can also reopen it. Closing the issue, or his Blocked to Ready move on
      the board, still clears it upstream of this check.
    - An agent cannot clear it. A later "None", a dropped line or an agent's tick changes nothing, so a
      wrong Action Items section can never hide a decision he still owes.
    Outside accounts are ignored entirely."""
    waiting = False
    for login, body in entries:
        if boss_answer(login, body):
            block = action_block(body) if (login or "").lower() == BOSS.lower() else None
            waiting = bool(block) and any(boss_line_is_open_item(ln) for ln in block.splitlines())
            continue
        if (login or "").lower() not in TRUSTED_LOGINS or not body or NUDGE_MARK in body:
            continue
        block = action_block(body)
        if block and any(boss_line_is_open_item(ln) for ln in block.splitlines()):
            waiting = True
    return waiting


BLOCKED_BY_RE = re.compile(
    r"(?i)\bblocked[\s-]*by(?:[ \t]*:[ \t]*|[ \t]+)#(\d+)"
    r"|\bdepends?[ \t]+on(?:[ \t]*:[ \t]*|[ \t]+)#(\d+)"
)


def blocker_refs(body):
    if not body or NUDGE_MARK in body:
        return set()
    return {int(m.group(1) or m.group(2)) for m in BLOCKED_BY_RE.finditer(body)}


def open_blockers(issue, open_nums):
    """Numbers named by 'blocked by #N' or 'depends on #N' (same repo) that are still open as an issue or PR."""
    bodies = [issue.get("body")] + [c.get("body") for c in issue["comments"]["nodes"]]
    return set().union(*(blocker_refs(body) for body in bodies)) & open_nums - {issue["number"]}


def owner_unblock(events, project, comments):
    """Return the owner unblock time for this board, unless the owner superseded it."""
    moves = [
        e
        for e in events
        if (e.get("project") or {}).get("id") == project
        and (e.get("actor") or {}).get("__typename") == "User"
        and (e.get("actor") or {}).get("login") == BOSS
        and e["createdAt"] >= OWNER_UNBLOCK_SINCE
    ]
    if not moves:
        return None
    last = moves[0]  # GitHub timeline read newest-first, including same-second moves.
    if (last["previousStatus"], last["status"]) != ("Blocked", "Ready"):
        return None
    at = last["createdAt"]
    if any(
        (c.get("author") or {}).get("login") == BOSS
        and (c.get("createdAt") or "") >= at
        and has_lane_directive(c.get("body") or "")
        for c in comments
    ):
        return None
    return at


def later_blocker(issue, open_nums, at):
    """Identify new human requests and new dependency references, not repeats of old blockers."""
    previous = [{"body": issue.get("body")}]
    later = []
    for c in issue["comments"]["nodes"]:
        (later if (c.get("createdAt") or "") > at else previous).append(c)
    old_refs = set().union(*(blocker_refs(c.get("body")) for c in previous))
    old_asks = {
        " ".join(line.lower().split())
        for c in previous
        for line in (action_block(c["body"]) or "").splitlines()
        if boss_line_is_open_item(line)
    }
    # Only the latest non-empty Action Items block can still be open.
    has_new_ask = False
    for c in reversed(later):
        if NUDGE_MARK in (c["body"] or ""):
            continue
        block = action_block(c["body"])
        if not block:
            continue
        login = (c.get("author") or {}).get("login") or ""
        has_new_ask = bool(login and not login.endswith("[bot]")) and any(
            boss_line_is_open_item(line) and " ".join(line.lower().split()) not in old_asks
            for line in block.splitlines()
        )
        break
    new_refs = set().union(*(blocker_refs(c.get("body")) for c in later)) - old_refs
    reasons = ["new open Action Item for the owner"] if has_new_ask else []
    reasons += [f"open dependency #{n}" for n in sorted(new_refs & open_nums - {issue["number"]})]
    return reasons


# Triage emits one of these two assignment lines after the assignee write succeeds.
# Match the existing run marker and the whole notice, not text quoted in an ordinary reply.
TRIAGE_ASSIGNMENT_NOTICE = re.compile(
    r"<!-- chief-post:run=[0-9]+ -->\r?\nAssigned to @([A-Za-z0-9-]+)(?:\.|: [^\r\n]+)"
)


def has_spec_signal(issue):
    """Owner filing, a non-assignee human comment, or a confirmed Admiral triage notice."""
    if (issue.get("author") or {}).get("login") == BOSS:
        return True
    assignees = {a["login"].lower() for a in issue["assignees"].get("nodes", [])}
    for c in issue["comments"]["nodes"]:
        author = c.get("author") or {}
        login = (author.get("login") or "").lower()
        kind = author.get("__typename")
        body = c.get("body") or ""
        if not login:
            continue
        # GraphQL normally returns the Bot login without the [bot] suffix.
        if login.removesuffix("[bot]") == "admiral-worlock":
            notice = TRIAGE_ASSIGNMENT_NOTICE.fullmatch(body.rstrip("\r\n"))
            if kind == "Bot":
                from chief.triage_recovery import ready_notice

                if (notice and notice[1].lower() in assignees) or ready_notice(
                    body, issue.get("number"), assignees
                ):
                    return True
        elif kind == "User" and not login.endswith("[bot]") and login not in assignees:
            return True
    return False


def lane_for_issue(issue, branches, open_nums=frozenset(), *, ignore_blockers=False):
    if issue["state"] != "OPEN":
        return "Done"
    bodies = [((issue.get("author") or {}).get("login"), issue.get("body"))] + [
        ((c.get("author") or {}).get("login"), c.get("body")) for c in issue["comments"]["nodes"]
    ]
    names = {lbl["name"] for lbl in issue["labels"]["nodes"]}
    override = lane_override(issue["comments"]["nodes"])
    if override and not (ignore_blockers and override == "Blocked"):
        if not ignore_blockers and "needs-human" in names and override != "Blocked":
            return "Blocked"
        return override
    if (
        not ignore_blockers
        and "digest" not in names
        and ("needs-human" in names or boss_has_action_item(bodies))
    ):
        return "Blocked"
    if (
        not ignore_blockers
        and issue["assignees"]["totalCount"] > 0
        and open_blockers(issue, open_nums)
    ):
        return "Blocked"
    if any(p["state"] == "OPEN" for p in issue["closedByPullRequestsReferences"]["nodes"]):
        return "In Review"
    assigned = issue["assignees"]["totalCount"] > 0
    if assigned and issue["number"] in branches:
        return "In Progress"
    if assigned:
        return "Ready" if has_spec_signal(issue) else "Backlog"
    return "Backlog"


def pr_merge_ready(pr):
    """Current-head merge evidence (#628): an approval bound to the exact head and a fully
    green check rollup. Stale approvals and red, pending or unverified checks are not ready."""
    head = pr.get("headRefOid") or ""
    reviews = [r["state"] for r in pr["latestReviews"]["nodes"]]
    if "CHANGES_REQUESTED" in reviews:
        return False
    if not any(
        r["state"] == "APPROVED" and (r.get("commit") or {}).get("oid") == head
        for r in pr["latestReviews"]["nodes"]
    ):
        return False
    nodes = (pr.get("commits") or {}).get("nodes") or []
    rollup = nodes and (nodes[0].get("commit") or {}).get("statusCheckRollup")
    return bool(rollup) and rollup.get("state") == "SUCCESS"


def lane_for_pr(pr):
    if pr["state"] != "OPEN":
        return "Done"
    if pr["isDraft"] or not pr_merge_ready(pr):
        return "In Review"
    return "Blocked"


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


OWNER_HISTORY = """query($id:ID!,$before:String){node(id:$id){... on Issue{
 timelineItems(last:30,before:$before,itemTypes:[PROJECT_V2_ITEM_STATUS_CHANGED_EVENT, REOPENED_EVENT]){
 pageInfo{hasPreviousPage startCursor} nodes{__typename ... on ReopenedEvent{createdAt}
 ... on ProjectV2ItemStatusChangedEvent{createdAt actor{login __typename} project{id} previousStatus status}}}}}}"""


def owner_aware_lane(issue, branches, open_nums, project, current, label):
    """Shared board decision; consult owner history before changing an open card."""
    lane = lane_for_issue(issue, branches, open_nums)
    if issue["state"] != "OPEN" or current is None or current == lane:
        return lane
    comments = issue["comments"]["nodes"]
    try:
        before = None
        while True:
            d = gql(OWNER_HISTORY, id=issue["id"], **({"before": before} if before else {}))
            timeline = d["node"]["timelineItems"]
            events = []
            done = False
            for e in reversed(timeline["nodes"]):
                if e["createdAt"] < OWNER_UNBLOCK_SINCE or e.get("__typename") == "ReopenedEvent":
                    done = True
                    break
                events.append(e)
            owner_moves = [
                e
                for e in events
                if (e.get("project") or {}).get("id") == project
                and (e.get("actor") or {}).get("login") == BOSS
                and (e.get("actor") or {}).get("__typename") == "User"
            ]
            if owner_moves or done or not timeline["pageInfo"]["hasPreviousPage"]:
                break
            cursor = timeline["pageInfo"]["startCursor"]
            if not cursor or cursor == before:
                raise ValueError("owner history pagination did not advance")
            before = cursor
        if owner_moves:
            last = owner_moves[0]
            superseded = any(
                (c.get("author") or {}).get("login") == BOSS
                and (c.get("createdAt") or "") >= last["createdAt"]
                and has_lane_directive(c.get("body") or "")
                for c in comments
            )
            if not superseded and (last["previousStatus"], last["status"]) != (
                "Blocked",
                "Ready",
            ):
                explicit = last["status"]
                if explicit in LANE_BY_WORD.values():
                    print(f"hold {label}: explicit owner lane {explicit}")
                    return explicit
        if lane != "Blocked" or current == "Blocked":
            return lane
        at = owner_unblock(owner_moves, project, comments)
    except (RuntimeError, KeyError, TypeError, ValueError):
        print(f"::warning::{label}: held {current}; could not verify owner lane history")
        return current
    if not at:
        return lane
    if reasons := later_blocker(issue, open_nums, at):
        message = (
            f"{label}: new blocker after owner unblock ({', '.join(reasons)}); holding {current}"
        )
        print(f"::warning::{message}")
        if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(summary, "a") as f:
                print(f"- {message}", file=f)
        return current
    print(f"hold {label}: owner unblock supersedes the prior blocker")
    forward = lane_for_issue(issue, branches, open_nums, ignore_blockers=True)
    order = {"Backlog": 0, "Ready": 1, "In Progress": 2, "In Review": 3}
    return max((current, "Ready", forward), key=lambda status: order.get(status, -1))


STATUS_NOW = """query($id:ID!){node(id:$id){... on ProjectV2Item{
 status:fieldValueByName(name:"Status"){... on ProjectV2ItemFieldSingleSelectValue{name updatedAt}}}}}"""


def status_changed(item, observed, label):
    """Re-read before a write so work computed before a concurrent drag is discarded."""
    try:
        current = gql(STATUS_NOW, id=item)["node"]["status"]
    except (RuntimeError, KeyError, TypeError, ValueError):
        print(f"::warning::{label}: did not write Status; could not recheck the board")
        return True
    if current != observed:
        print(f"hold {label}: Status changed during this pass; leave the newer move in place")
        return True
    return False


PROJ = """query($org:String!,$n:Int!){organization(login:$org){projectV2(number:$n){id
 field(name:"Status"){... on ProjectV2SingleSelectField{id options{id name}}}}}}"""
ITEMS = """query($org:String!,$n:Int!,$after:String){organization(login:$org){projectV2(number:$n){
 items(first:100,after:$after){pageInfo{hasNextPage endCursor} nodes{id
 status:fieldValueByName(name:"Status"){... on ProjectV2ItemFieldSingleSelectValue{name updatedAt}}
 content{__typename ... on Issue{id state repository{visibility}} ... on PullRequest{id state repository{visibility}}}}}}}}"""
REPOS = """query($org:String!,$after:String){organization(login:$org){repositories(first:50,after:$after,isArchived:false,privacy:PUBLIC){
 pageInfo{hasNextPage endCursor} nodes{name visibility}}}}"""
REPO = """query($org:String!,$name:String!){repository(owner:$org,name:$name){
 refs(refPrefix:"refs/heads/",first:100){nodes{name}}
 issues(states:OPEN,first:100){nodes{id number state url body author{login} comments(last:20){nodes{url body createdAt author{login __typename}}} assignees(first:10){totalCount nodes{login}} labels(first:30){nodes{name}}
  closedByPullRequestsReferences(first:10,includeClosedPrs:false){nodes{state}}}}
 pullRequests(states:OPEN,first:100){nodes{id number state isDraft headRefOid latestReviews(first:10){nodes{state commit{oid}}}
  commits(last:1){nodes{commit{statusCheckRollup{state}}}}}}}}"""
ADD = (
    """mutation($p:ID!,$c:ID!){addProjectV2ItemById(input:{projectId:$p,contentId:$c}){item{id}}}"""
)
SET = """mutation($p:ID!,$i:ID!,$f:ID!,$o:String!){updateProjectV2ItemFieldValue(input:{projectId:$p,itemId:$i,
 fieldId:$f,value:{singleSelectOptionId:$o}}){projectV2Item{id}}}"""


PR_BLOCKER_THREAD = """query($id:ID!){node(id:$id){... on PullRequest{headRefOid
 comments(last:30){nodes{url body author{login __typename}}}}}}"""


def allow_blocked(label, current, source):
    """An automatic transition needs a visible, matching explanation."""
    if current == "Blocked":
        return True
    if source:
        print(f"{label}: Blocked explanation: {source}")
        return True
    print(f"::warning::{label}: no current thread explanation; not moving to Blocked")
    return False


def main():
    from chief import blocked_reason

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
    observed = {}
    for it in paged(ITEMS, ["organization", "projectV2", "items"], org=org, n=num):
        c = it.get("content") or {}
        if c.get("id") and (c.get("repository") or {}).get("visibility") == "PUBLIC":
            observed[c["id"]] = it["status"]
            cards[c["id"]] = (it["id"], (it["status"] or {}).get("name"), c["state"])
    want = {}  # content id -> (label, lane)
    skip = set(os.environ.get("SKIP_REPOS", "demo-repository,starter-template").split(","))
    for r in paged(REPOS, ["organization", "repositories"], org=org):
        if r.get("visibility") != "PUBLIC" or r["name"] in skip:
            continue
        d = gql(REPO, org=org, name=r["name"])["repository"]
        branches = {int(m.group(1)) for b in d["refs"]["nodes"] if (m := BRANCH.match(b["name"]))}
        open_nums = {i["number"] for i in d["issues"]["nodes"]} | {
            pr["number"] for pr in d["pullRequests"]["nodes"]
        }
        for i in d["issues"]["nodes"]:
            label = f"{r['name']}#{i['number']}"
            cur = cards.get(i["id"], (None, None, None))[1]
            lane = owner_aware_lane(i, branches, open_nums, pid, cur, label)
            if lane == "Blocked" and cur != "Blocked" and "Blocked" in opts:
                source = blocked_reason.issue_source(
                    [i] + i["comments"]["nodes"],
                    open_blockers(i, open_nums) if i["assignees"]["totalCount"] else set(),
                    any(lbl["name"] == "needs-human" for lbl in i["labels"]["nodes"]),
                    action_block,
                    boss_line_is_open_item,
                )
                if not allow_blocked(label, cur, source):
                    continue
            ev = issue_evidence(i, lane, branches)
            want[i["id"]] = (label, lane, ev)
        for pr in d["pullRequests"]["nodes"]:
            lane = lane_for_pr(pr)
            label = f"{r['name']}#{pr['number']} (PR)"
            cur = cards.get(pr["id"], (None, None, None))[1]
            if lane == "Blocked" and "Blocked" in opts:
                try:
                    detail = gql(PR_BLOCKER_THREAD, id=pr["id"])["node"]
                    source = (
                        blocked_reason.pr_source(detail["comments"]["nodes"], pr["headRefOid"])
                        if detail["headRefOid"] == pr["headRefOid"]
                        else None
                    )
                except (RuntimeError, KeyError, TypeError, ValueError):
                    source = None
                if source is None:
                    lane = "In Review"
                elif cur != "Blocked" and not allow_blocked(label, cur, source):
                    continue
            pr_nodes = (pr.get("commits") or {}).get("nodes") or []
            pr_rollup = pr_nodes and (pr_nodes[0].get("commit") or {}).get("statusCheckRollup")
            ev = hashlib.sha1(
                json.dumps(
                    {
                        "lane": lane,
                        "state": pr["state"],
                        "draft": pr["isDraft"],
                        "head": pr["headRefOid"],
                        "rollup": (pr_rollup or {}).get("state"),
                        "reviews": sorted(r["state"] for r in pr["latestReviews"]["nodes"]),
                    },
                    sort_keys=True,
                ).encode()
            ).hexdigest()
            want[pr["id"]] = (label, lane, ev)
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
            if not DRY and status_changed(item, observed[cid], label):
                held += 1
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
