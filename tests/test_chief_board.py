"""Tests for the issue lanes once status: labels are gone. No network."""

import importlib.util
import pathlib
import sys
from unittest.mock import patch

root = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root / ".github/scripts"))
spec = importlib.util.spec_from_file_location(
    "chief_board", root / ".github/scripts/chief/board.py"
)
b = importlib.util.module_from_spec(spec)
spec.loader.exec_module(b)
fails = 0


def check(name, a, e):
    global fails
    if a == e:
        print("ok  ", name)
    else:
        print("FAIL", name, a, e)
        fails += 1


def issue(
    n=7,
    state="OPEN",
    assignees=0,
    labels=(),
    prs=(),
    body="x",
    comments=(),
    author="VetchTheSpy",
    commenters=(),
    commenter_types=(),
):
    logins = ["mindfazer"] * assignees if isinstance(assignees, int) else list(assignees)
    nodes = []
    for i, c in enumerate(comments):
        login = commenters[i] if i < len(commenters) else "VetchTheSpy"
        kind = commenter_types[i] if i < len(commenter_types) else "User"
        nodes.append({"body": c, "author": {"login": login, "__typename": kind}})
    return {
        "number": n,
        "state": state,
        "body": body,
        "author": {"login": author},
        "comments": {"nodes": nodes},
        "labels": {"nodes": [{"name": lbl} for lbl in labels]},
        "assignees": {"totalCount": len(logins), "nodes": [{"login": lg} for lg in logins]},
        "closedByPullRequestsReferences": {"nodes": [{"state": s} for s in prs]},
    }


check("closed is Done", b.lane_for_issue(issue(state="CLOSED"), set()), "Done")
check("unassigned is Backlog", b.lane_for_issue(issue(), set()), "Backlog")
check(
    "assigned without a spec signal stays Backlog",
    b.lane_for_issue(issue(assignees=1), set()),
    "Backlog",
)
check(
    "owner-filed and assigned is Ready",
    b.lane_for_issue(issue(assignees=1, author="hgosalia"), set()),
    "Ready",
)
check(
    "assigned with a human non-assignee comment is Ready",
    b.lane_for_issue(issue(assignees=1, comments=["looks good"]), set()),
    "Ready",
)
notice = "<!-- chief-post:run=50209846908 -->\nAssigned to @mindfazer: workflow cleanup\n"
for name, login, kind, body, expected in (
    ("GraphQL bot login", "admiral-worlock", "Bot", notice, "Ready"),
    ("suffixed bot login", "admiral-worlock[bot]", "Bot", notice, "Ready"),
    ("notice without a reason", "admiral-worlock", "Bot", notice.split(": workflow")[0] + ".\n", "Ready"),
    ("former assignee notice", "admiral-worlock", "Bot", notice.replace("mindfazer", "VetchTheSpy"), "Backlog"),
    ("ordinary reply", "admiral-worlock", "Bot", "thanks for the update", "Backlog"),
    ("marked ordinary reply and quoted notice", "admiral-worlock", "Bot", "<!-- chief-post:run=1 -->\nFYI\n> Assigned to @mindfazer.", "Backlog"),
    ("no run marker", "admiral-worlock", "Bot", "Assigned to @mindfazer.", "Backlog"),
    ("different bot", "example-app", "Bot", notice, "Backlog"),
    ("a bot nudge", "admiral-worlock", "Bot", "<!-- admiral-worlock-nudge -->\n" + notice, "Backlog"),
    ("human copies the bot login", "admiral-worlock", "User", notice, "Backlog"),
    ("assignee copies the notice", "mindfazer", "User", notice, "Backlog"),
):
    check(
        f"Admiral triage: {name}",
        b.lane_for_issue(
            issue(assignees=1, comments=[body], commenters=[login], commenter_types=[kind]), set()
        ),
        expected,
    )
check(
    "assigned with only an Admiral bot comment stays Backlog",
    b.lane_for_issue(
        issue(assignees=1, comments=["triaged"], commenters=["admiral-worlock[bot]"]), set()
    ),
    "Backlog",
)
check(
    "assigned with only a nudge stays Backlog",
    b.lane_for_issue(
        issue(
            assignees=1,
            comments=["<!-- admiral-worlock-nudge -->\nNo activity"],
            commenters=["admiral-worlock"],
            commenter_types=["Bot"],
        ),
        set()
    ),
    "Backlog",
)
check(
    "assigned with only the assignee's own comment stays Backlog",
    b.lane_for_issue(
        issue(assignees=1, comments=["starting"], commenters=["mindfazer"]), set()
    ),
    "Backlog",
)
check(
    "assigned with a pushed branch is In Progress",
    b.lane_for_issue(issue(assignees=1), {7}),
    "In Progress",
)
check("a branch with no assignee stays Backlog", b.lane_for_issue(issue(), {7}), "Backlog")
check(
    "open linked PR is In Review",
    b.lane_for_issue(issue(assignees=1, prs=["OPEN"]), {7}),
    "In Review",
)
check(
    "old status:ready label alone no longer moves a card",
    b.lane_for_issue(issue(labels=["status:ready"]), set()),
    "Backlog",
)
check(
    "old status:in-progress label alone no longer moves a card",
    b.lane_for_issue(issue(labels=["status:in-progress"]), set()),
    "Backlog",
)
check(
    "Boss action item is Blocked",
    b.lane_for_issue(
        issue(assignees=1, body="Why\n\n## Action Items\n- [ ] Boss (@hgosalia): decide"), set()
    ),
    "Blocked",
)
BOSS = "Why\n\n## Action Items\n- [ ] Boss (@hgosalia): decide"
check(
    "empty Action Items heading later does not clear the Boss item",
    b.lane_for_issue(
        issue(assignees=1, body=BOSS, comments=["agreed, nothing new\n\nAction items\n"]), set()
    ),
    "Blocked",
)
check(
    "comment with no Action Items at all does not clear it",
    b.lane_for_issue(issue(assignees=1, body=BOSS, comments=["thanks"]), set()),
    "Blocked",
)
check(
    "our own nudge does not clear it",
    b.lane_for_issue(
        issue(
            assignees=1,
            body=BOSS,
            comments=[
                "<!-- admiral-worlock-nudge -->\nNo activity\n\n## Action Items\n- [ ] Post a status update."
            ],
        ),
        set(),
    ),
    "Blocked",
)
check(
    "an agent's later None does not clear it",
    b.lane_for_issue(
        issue(assignees=1, body=BOSS, comments=["done\n\n**Action Items**\n- None.\n"]), set()
    ),
    "Blocked",
)
check(
    "the Boss's own later None clears it",
    b.lane_for_issue(
        issue(assignees=1, body=BOSS, comments=["done\n\n**Action Items**\n- None.\n"], commenters=["hgosalia"]), set()
    ),
    "Ready",
)
check(
    "an agent ticking the Boss item does not clear it",
    b.lane_for_issue(
        issue(
            assignees=1, body=BOSS, comments=["x\n\nAction Items\n- [x] Boss (@hgosalia): decide"]
        ),
        set(),
    ),
    "Blocked",
)
check(
    "the Boss ticking his own item clears it",
    b.lane_for_issue(
        issue(
            assignees=1, body=BOSS, comments=["x\n\nAction Items\n- [x] Boss (@hgosalia): decide"],
            commenters=["hgosalia"],
        ),
        set(),
    ),
    "Ready",
)
check(
    "Boss item in a comment, then an empty block, still Blocked",
    b.lane_for_issue(
        issue(
            assignees=1, comments=["a\n\nAction Items\n- The Boss: confirm", "b\n\nAction items\n"]
        ),
        set(),
    ),
    "Blocked",
)
check(
    "an agent's newer block naming someone else keeps the Boss item: Blocked",
    b.lane_for_issue(
        issue(
            assignees=1,
            comments=[
                "a\n\nAction Items\n- The Boss: confirm",
                "b\n\nAction Items\n- mindfazer: build",
            ],
        ),
        set(),
    ),
    "Blocked",
)
check(
    "the Boss answering, then a block naming someone else: Ready",
    b.lane_for_issue(
        issue(
            assignees=1,
            comments=[
                "a\n\nAction Items\n- The Boss: confirm",
                "yes, A",
                "b\n\nAction Items\n- mindfazer: build",
            ],
            commenters=["VetchTheSpy", "hgosalia", "VetchTheSpy"],
        ),
        set(),
    ),
    "Ready",
)
check(
    "needs-human issue is Blocked even when unassigned",
    b.lane_for_issue(issue(labels=["needs-human"]), set()),
    "Blocked",
)
check(
    "needs-human issue with a branch is still Blocked",
    b.lane_for_issue(issue(assignees=1, labels=["needs-human"]), {7}),
    "Blocked",
)
check(
    "needs-human on a closed issue is Done",
    b.lane_for_issue(issue(state="CLOSED", labels=["needs-human"]), set()),
    "Done",
)
check(
    "needs-human on the digest issue is ignored",
    b.lane_for_issue(issue(labels=["needs-human", "digest"]), set()),
    "Backlog",
)
PRIO = "Why\n\n## Action Items\n- The Boss (@hgosalia): priority call."
check(
    "bare priority call does not block",
    b.lane_for_issue(issue(assignees=1, body=PRIO, comments=["noted"]), set()),
    "Ready",
)
check(
    "set priority line does not block",
    b.lane_for_issue(
        issue(
            assignees=1, body="x\n\n## Action Items\n- [ ] @hgosalia: set priority", comments=["noted"]
        ),
        set(),
    ),
    "Ready",
)
check(
    "Boss (@hgosalia): priority call does not block",
    b.lane_for_issue(
        issue(
            assignees=1,
            body="x\n\n## Action Items\n- Boss (@hgosalia): priority call",
            comments=["noted"],
        ),
        set(),
    ),
    "Ready",
)
check(
    "priority plus a real question still blocks",
    b.lane_for_issue(
        issue(
            assignees=1,
            body="x\n\n## Action Items\n- Boss (@hgosalia): priority call, and OK with the endpoint?",
        ),
        set(),
    ),
    "Blocked",
)
check(
    "priority line plus a real decision line still blocks",
    b.lane_for_issue(
        issue(assignees=1, body=PRIO + "\n- The Boss (@hgosalia): pick A or B"), set()
    ),
    "Blocked",
)
check(
    "an agent's later priority-only block does not clear an earlier real item",
    b.lane_for_issue(issue(assignees=1, body=BOSS, comments=[PRIO]), set()),
    "Blocked",
)
check(
    "the Boss's own priority-only block clears an earlier real item",
    b.lane_for_issue(issue(assignees=1, body=BOSS, comments=[PRIO], commenters=["hgosalia"]), set()),
    "Ready",
)
check(
    "assigned, blocked by an open PR: Blocked",
    b.lane_for_issue(issue(assignees=1, comments=["Blocked by #90 until it merges."]), set(), {90}),
    "Blocked",
)
check(
    "blocked by an open issue in the body: Blocked",
    b.lane_for_issue(issue(assignees=1, body="Depends on #12"), {7}, {12}),
    "Blocked",
)
for declaration in ("Blocked by: #90", "Depends on: #90"):
    check(
        "explicit blocker parks the card: " + declaration,
        b.lane_for_issue(issue(assignees=1, body=declaration), set(), {90}),
        "Blocked",
    )
check(
    "a cross-repo blocker cannot be mistaken for a same-repo blocker",
    b.lane_for_issue(issue(assignees=1, author="hgosalia", body="Blocked by: hothsys/other#90"), set(), {90}),
    "Ready",
)
check(
    "blocker no longer open: Ready",
    b.lane_for_issue(issue(assignees=1, comments=["blocked by #90"]), set(), set()),
    "Ready",
)
check(
    "blocker merged, branch pushed: In Progress",
    b.lane_for_issue(issue(assignees=1, comments=["blocked by #90"]), {7}, set()),
    "In Progress",
)
check(
    "unassigned issue naming a blocker stays Backlog",
    b.lane_for_issue(issue(comments=["blocked by #90"]), set(), {90}),
    "Backlog",
)
check(
    "self reference is ignored",
    b.lane_for_issue(issue(assignees=1, comments=["blocked by #7"]), set(), {7}),
    "Ready",
)
check(
    "our own nudge text is ignored",
    b.lane_for_issue(
        issue(
            assignees=1,
            comments=["<!-- admiral-worlock-nudge -->\nblocked by #90", "looks right"],
        ),
        set(),
        {90},
    ),
    "Ready",
)
check(
    "no phrase, open numbers around: Ready",
    b.lane_for_issue(issue(assignees=1, comments=["see #90"]), set(), {90}),
    "Ready",
)


# anti-flip (#403): should_move verdicts
NOW = 1_700_000_000


def st(lane="Ready", prev="Backlog", moved_at=NOW - 100, evidence="h1", flips=()):
    return {
        "lane": lane,
        "prev": prev,
        "moved_at": moved_at,
        "evidence": evidence,
        "flips": list(flips),
    }


check("fresh card moves", b.should_move(None, "Backlog", "Ready", "h1", NOW), "move")
check(
    "same evidence, returning to a recent lane: held",
    b.should_move(st(), "Backlog", "Ready", "h1", NOW),
    "no-new-evidence",
)
check(
    "changed evidence, new direction: moves",
    b.should_move(st(), "Backlog", "In Progress", "h2", NOW),
    "move",
)
check(
    "changed evidence back to prev lane: still moves past the cooldown",
    b.should_move(st(moved_at=NOW - 4000), "Backlog", "Backlog", "h2", NOW),
    "move",
)
check(
    "move back to prev lane inside the cooldown: held",
    b.should_move(
        st(lane="Ready", prev="Backlog", moved_at=NOW - 600), "Backlog", "Backlog", "h2", NOW
    ),
    "cooldown",
)
check(
    "move to a third lane inside the cooldown is fine",
    b.should_move(
        st(lane="Ready", prev="Backlog", moved_at=NOW - 600), "Backlog", "In Review", "h2", NOW
    ),
    "move",
)
check(
    "3 moves in 24h: held",
    b.should_move(st(flips=[NOW - 100, NOW - 200, NOW - 300]), "Backlog", "In Review", "h2", NOW),
    "flip-cap",
)
check(
    "old flips fall out of the window",
    b.should_move(
        st(flips=[NOW - 90000, NOW - 95000, NOW - 100000]), "Backlog", "In Review", "h2", NOW
    ),
    "move",
)
check(
    "flip cap never suppresses a Blocked move",
    b.should_move(st(flips=[NOW - 100, NOW - 200, NOW - 300]), "Ready", "Blocked", "h2", NOW),
    "move",
)
check(
    "cooldown never suppresses a Blocked move",
    b.should_move(
        st(lane="Ready", prev="Blocked", moved_at=NOW - 60), "Ready", "Blocked", "h1", NOW
    ),
    "move",
)


# human lane moves win (#485): manual_hold
def cm(body, login="hgosalia"):
    return {"body": body, "author": {"login": login}}


check("no state yet: not a manual hold", b.manual_hold(None, "Ready", "h1"), False)
check(
    "board matches the recorded lane: not a manual hold",
    b.manual_hold(st(lane="Blocked"), "Blocked", "h1"),
    False,
)
check(
    "board differs from the recorded lane, evidence unchanged: manual hold",
    b.manual_hold(st(lane="Blocked"), "Ready", "h1"),
    True,
)
check(
    "changed evidence releases the hold",
    b.manual_hold(st(lane="Blocked"), "Ready", "h2"),
    False,
)

# lane_override: '@admiral-worlock lane <Lane>'
check("no directive: None", b.lane_override([cm("looks good")]), None)
check(
    "a human directive forces the lane",
    b.lane_override([cm("@admiral-worlock lane Ready")]),
    "Ready",
)
check(
    "case and a colon do not matter",
    b.lane_override([cm("@Admiral-Worlock lane: blocked")]),
    "Blocked",
)
check(
    "two-word lanes work, hyphen or space",
    b.lane_override([cm("@admiral-worlock lane in review"), cm("@admiral-worlock lane in-progress")]),
    "In Progress",
)
check("the latest directive wins", b.lane_override([cm("@admiral-worlock lane Ready"), cm("@admiral-worlock lane Blocked")]), "Blocked")
check(
    "'lane auto' hands the card back",
    b.lane_override([cm("@admiral-worlock lane Ready"), cm("@admiral-worlock lane auto")]),
    None,
)
check(
    "'lane clear' hands the card back",
    b.lane_override([cm("@admiral-worlock lane Ready"), cm("@admiral-worlock lane clear")]),
    None,
)
check(
    "a bot directive never directs",
    b.lane_override([cm("@admiral-worlock lane Ready", "admiral-worlock[bot]")]),
    None,
)
check(
    "a marker quoted by a human does not hide their directive",
    b.lane_override([cm("<!-- admiral-worlock-nudge -->\n@admiral-worlock lane Ready")]),
    "Ready",
)
check(
    "an Admiral nudge never directs",
    b.lane_override(
        [cm("<!-- admiral-worlock-nudge -->\n@admiral-worlock lane Ready", "admiral-worlock[bot]")]
    ),
    None,
)
check("an outside lane directive never directs", b.lane_override([cm("@admiral-worlock lane Ready", "outsider")]), None)
check("a trusted lane directive directs", b.lane_override([cm("@admiral-worlock lane Ready", "mindfazer")]), "Ready")
# plain-English lane phrases (#816): fixed list, exact after the mention
check(
    "plain move to backlog directs",
    b.lane_override([cm("@admiral-worlock move to backlog")]),
    "Backlog",
)
check(
    "plain move this to backlog directs",
    b.lane_override([cm("@Admiral-Worlock move this to backlog.")]),
    "Backlog",
)
check(
    "plain phrase latest wins over lane command",
    b.lane_override([cm("@admiral-worlock lane Ready"), cm("@admiral-worlock move to backlog")]),
    "Backlog",
)
check(
    "lane auto clears a plain phrase",
    b.lane_override([cm("@admiral-worlock move to backlog"), cm("@admiral-worlock lane auto")]),
    None,
)
check(
    "plain move to ready directs",
    b.lane_override([cm("@admiral-worlock move to ready")]),
    "Ready",
)
check(
    "plain move this to in progress directs",
    b.lane_override([cm("@admiral-worlock move this to in-progress")]),
    "In Progress",
)
check(
    "plain phrase on a later line does nothing",
    b.lane_override([cm("thanks\n@admiral-worlock move to backlog")]),
    None,
)
check(
    "plain phrase with a suffix does nothing",
    b.lane_override([cm("@admiral-worlock move to backlog once Pillow is out")]),
    None,
)
check(
    "plain phrase with double spaces does nothing",
    b.lane_override([cm("@admiral-worlock  move to backlog")]),
    None,
)
check(
    "plain phrase mid-sentence does nothing",
    b.lane_override([cm("please @admiral-worlock move to backlog soon")]),
    None,
)
check(
    "quoted plain phrase does nothing",
    b.lane_override([cm("> @admiral-worlock move to backlog")]),
    None,
)
check(
    "quoted lane command does nothing", b.lane_override([cm("> @admiral-worlock lane Ready")]), None
)
check(
    "outside plain phrase never directs",
    b.lane_override([cm("@admiral-worlock move to backlog", "outsider")]),
    None,
)
check(
    "bot plain phrase never directs",
    b.lane_override([cm("@admiral-worlock move to backlog", "admiral-worlock[bot]")]),
    None,
)
check(
    "plain phrase cannot override needs-human",
    b.lane_for_issue(
        issue(assignees=1, labels=["needs-human"], comments=["@admiral-worlock move to backlog"]),
        set(),
    ),
    "Blocked",
)
check("outside None does not clear a Boss wait", b.boss_has_action_item([("mindfazer", "## Action Items\n- [ ] @hgosalia: decide"), ("outsider", "## Action Items\nNone")]), True)
for form in ("Boss: run the Mac steps", "The Boss: run the Mac steps", "@hgosalia: run the Mac steps", "Boss (@hgosalia): run the Mac steps"):
    check(f"owner actor form counts: {form.split(':')[0]}", b.boss_has_action_item([("mindfazer", "## Action Items\n- [ ] " + form)]), True)
for form in ("Boss: priority call.", "The Boss: priority call.", "@hgosalia: priority call.", "Boss (@hgosalia): set the priority"):
    check(f"priority-only owner line does not count: {form.split(':')[0]}", b.boss_has_action_item([("mindfazer", "## Action Items\n- [ ] " + form)]), False)
check("checked owner item does not count", b.boss_has_action_item([("mindfazer", "## Action Items\n- [x] The Boss: run the Mac steps")]), False)
ASK = ("mindfazer", "## Action Items\n- [ ] @hgosalia: decide")
UNBLOCK = "Unblocked.\n\n<!-- admiral-worlock-unblock -->\n\n## Action Items\nNone"
# Only the Boss clears his own wait; an agent's later block never does (the #107 incidents).
check("agent None does not clear a Boss wait", b.boss_has_action_item([ASK, ("VetchTheSpy", "## Action Items\nNone")]), True)
check("asking agent's own later None does not clear it", b.boss_has_action_item([ASK, ("mindfazer", "status\n\n## Action Items\nNone")]), True)
check("agent dropping the line does not clear it", b.boss_has_action_item([ASK, ("mindfazer", "## Action Items\n- [ ] VetchTheSpy: review abc1234")]), True)
check("agent ticking it does not clear it", b.boss_has_action_item([ASK, ("mindfazer", "## Action Items\n- [x] @hgosalia: decide")]), True)
check("any Boss comment clears it", b.boss_has_action_item([ASK, ("hgosalia", "yes, go with option A")]), False)
check("Boss typing the ready trigger clears it", b.boss_has_action_item([ASK, ("hgosalia", "@admiral-worlock ready")]), False)
check("Boss lane handback is not an answer", b.boss_has_action_item([ASK, ("hgosalia", "@admiral-worlock lane auto")]), True)
check("Boss recheck command is not an answer", b.boss_has_action_item([ASK, ("hgosalia", "@admiral-worlock recheck")]), True)
check("Boss's own block can keep it open", b.boss_has_action_item([ASK, ("hgosalia", "thinking\n\n## Action Items\n- [ ] The Boss: decide by Friday")]), True)
check("marked Unblocked from the Admiral (thumbs-up) clears it", b.boss_has_action_item([ASK, ("admiral-worlock", UNBLOCK)]), False)
check("marked Unblocked, REST bot login form, clears it", b.boss_has_action_item([ASK, ("admiral-worlock[bot]", UNBLOCK)]), False)
check("an agent cannot forge the unblock marker", b.boss_has_action_item([ASK, ("mindfazer", UNBLOCK)]), True)
check("an unmarked Unblocked (agent typed ready) does not clear it", b.boss_has_action_item([ASK, ("admiral-worlock", "Unblocked.\n\n## Action Items\nNone")]), True)
check("a new ask after his answer reopens it", b.boss_has_action_item([ASK, ("hgosalia", "yes"), ("mindfazer", "## Action Items\n- [ ] Boss: merge order?")]), True)
check("lane: agent None after an ask keeps the issue Blocked", b.lane_for_issue(issue(assignees=1, comments=["## Action Items\n- [ ] @hgosalia: decide", "done\n\n## Action Items\nNone"], commenters=["mindfazer", "mindfazer"]), set()), "Blocked")
check("lane shortcut cannot override needs-human", b.lane_for_issue(issue(assignees=1, labels=["needs-human"], comments=["@admiral-worlock lane Ready"]), set()), "Blocked")
check(
    "a forced lane beats the computed one",
    b.lane_for_issue(
        issue(
            assignees=1,
            body=BOSS,
            comments=["@admiral-worlock lane Ready"],
        ),
        set(),
    ),
    "Ready",
)
check(
    "a forced lane never resurrects a closed issue",
    b.lane_for_issue(
        issue(state="CLOSED", comments=["@admiral-worlock lane Ready"]), set()
    ),
    "Done",
)
check(
    "a cleared directive leaves the computed lane",
    b.lane_for_issue(
        issue(
            assignees=1,
            body=BOSS,
            comments=["@admiral-worlock lane Ready", "@admiral-worlock lane auto"],
        ),
        set(),
    ),
    "Blocked",
)
# #521: the owner answered and removed the label before dragging to Ready.
project = "operations"
move = {"createdAt": "2026-12-11T17:28:46Z", "project": {"id": project},
        "actor": {"login": "hgosalia", "__typename": "User"},
        "previousStatus": "Blocked", "status": "Ready"}
item = issue(assignees=1, body="## Action Items\n- @hgosalia: choose required or advisory",
             comments=("Advisory only",))
item["createdAt"] = "2026-12-07T00:00:00Z"
item["comments"]["nodes"][0]["createdAt"] = "2026-12-11T17:28:38Z"
check("old ask alone would say Blocked", b.lane_for_issue(item, set()), "Blocked")
check("owner move clears stale blocker without cache", b.owner_unblock([move], project, []), move["createdAt"])
check("shared calculation progresses despite stale ask", b.lane_for_issue(item, {7}, ignore_blockers=True), "In Progress")


item["id"] = "issue-373"
status_event = {**move, "__typename": "ProjectV2ItemStatusChangedEvent"}
bot_move = {**status_event, "createdAt": "2026-12-11T17:33:15Z",
            "actor": {"login": "admiral-worlock", "__typename": "Bot"},
            "previousStatus": "Ready", "status": "Blocked"}
other_board = {**status_event, "project": {"id": "other"}}
other_user = {**status_event, "actor": {"login": "another-user", "__typename": "User"}}

def apply_owner_history(events, current="Ready", branches=frozenset(), open_nums=frozenset()):
    from contextlib import redirect_stdout
    from io import StringIO

    orig = b.gql
    out = StringIO()
    def fake_gql(query, **variables):
        if events is None:
            raise RuntimeError("simulated unavailable history")
        return {"node": {"timelineItems": {"nodes": events,
                "pageInfo": {"hasPreviousPage": False}}}}
    b.gql = fake_gql
    try:
        with redirect_stdout(out):
            lane = b.owner_aware_lane(item, branches, open_nums, project, current, ".github#373")
    finally:
        b.gql = orig
    return lane, out.getvalue()

check("#373 plain answer, label cleared, then drag: no Ready to Blocked", apply_owner_history([status_event])[0], "Ready")
check("bot move cannot supersede the owner move", apply_owner_history([status_event, bot_move])[0], "Ready")
check("only same-project owner move counts", apply_owner_history([other_board, other_user, bot_move])[0], "Blocked")
item["labels"]["nodes"] = [{"name": "needs-human"}]
check("drag before label removal: no bounce", apply_owner_history([status_event])[0], "Ready")
item["labels"]["nodes"] = []
check("cannot verify history: leave lane alone", apply_owner_history(None)[0], "Ready")
check("branch still advances", apply_owner_history([status_event], branches={7})[0], "In Progress")
item["closedByPullRequestsReferences"]["nodes"] = [{"state": "OPEN"}]
check("linked PR still advances", apply_owner_history([status_event], current="In Progress")[0], "In Review")
item["closedByPullRequestsReferences"]["nodes"] = []
item["comments"]["nodes"].append({**cm(item["body"], "VetchTheSpy"), "createdAt": "2026-12-11T17:33:00Z"})
check("copied ask is stale, not a new-blocker alert", "new blocker" in apply_owner_history([status_event])[1], False)
item["comments"]["nodes"].append({**cm("## Action Items\n- @hgosalia: choose rollout repo", "VetchTheSpy"), "createdAt": "2026-12-11T17:34:00Z"})
new_lane, report = apply_owner_history([status_event])
check("new unresolved ask is flagged without re-blocking", (new_lane, "new blocker" in report), ("Ready", True))
item["comments"]["nodes"].append({**cm("@admiral-worlock lane auto"), "createdAt": "2026-12-11T17:35:00Z"})
check("later owner handback restores ordinary calculation", apply_owner_history([status_event])[0], "Blocked")
item["state"] = "CLOSED"
check("closed issue is Done without replaying a previous owner move", apply_owner_history([status_event])[0], "Done")

# Exercise the cadence writer, not only the shared lane function.
item["state"] = "OPEN"
item["url"] = "https://example.invalid/issue"
item["comments"]["nodes"] = item["comments"]["nodes"][:1]
choices = ("Backlog", "Ready", "In Progress", "In Review", "Done", "Blocked")
current = {"name": "Ready", "updatedAt": status_event["createdAt"]}

def board_writes(events, final_status=current):
    writes = []
    def gql(query, **v):
        if query == b.PROJ:
            return {"organization": {"projectV2": {"id": project, "field": {"id": "status",
                    "options": [{"name": x, "id": x} for x in choices]}}}}
        if query == b.REPO:
            return {"repository": {"refs": {"nodes": []}, "issues": {"nodes": [item]},
                                   "pullRequests": {"nodes": []}}}
        if query == b.OWNER_HISTORY:
            return {"node": {"timelineItems": {"nodes": events, "pageInfo": {"hasPreviousPage": False}}}}
        if query == b.STATUS_NOW:
            return {"node": {"status": final_status}}
        if query == b.SET:
            writes.append(v["o"])
            return {}
        raise AssertionError("unexpected query")
    def paged(query, *_args, **_kwargs):
        if query == b.ITEMS:
            return [{"id": "card", "status": current, "content": {"id": item["id"], "state": "OPEN", "repository": {"visibility": "PUBLIC"}}}]
        return [{"name": ".github", "visibility": "PUBLIC"}]
    with (patch.object(b, "gql", gql), patch.object(b, "paged", paged),
          patch.object(b, "load_state", return_value=({"cards": {}, "flags": []}, True)),
          patch.object(b, "save_state")):
        b.main()
    return writes

check("cadence does not write Blocked in the #373 replay after cache loss", board_writes([status_event]), [])
check("cadence still blocks untouched issues", board_writes([]), ["Blocked"])
check("cadence skips a write if the board changed in flight", board_writes([], {"name": "In Review", "updatedAt": "later"}), [])
item.pop("url")
check("cadence holds if no visible explanation can be linked", board_writes([]), [])
sys.exit(1 if fails else 0)
