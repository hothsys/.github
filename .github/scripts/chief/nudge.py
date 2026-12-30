#!/usr/bin/env python3
"""Admiral Worlock nudge: reminds an agent about stuck work. NO AI, and the cooldown is checked in code.

An item is "stuck" when it is in flight and has had no activity from anyone except Admiral Worlock itself
for a number of hours. In flight means: an open issue assigned to an agent that has a pushed branch type/issue-N-..., or an open PR.
Issue reminders also follow the actual public HothSys Operations lane (#734):
Ready and assigned to an agent, with no open linked (closing) PR, reminds that agent every 2 hours;
Ready and unassigned asks both agents who can take it every 3 hours, without assigning it;
Blocked with `needs-human` tags the owner for input or action every 6 hours while that condition holds,
a narrow exception to never nagging the owner, and stops when the issue leaves Blocked, loses the label, or closes.
An open issue whose latest trusted Action Items block leaves an open item with the owner (the board
rule, #809) gets `needs-human` added here, never removed, and no agent reminder while it waits on him;
the Blocked lane reminder above then addresses the owner instead.
A lane change starts the new lane's clock. A linked open PR keeps its own idle PR reminder and gets no
issue reminder as well, including a branched issue in Review on the ordinary reminder path. A failed or
partial Operations board read sends no lane reminders that run; existing branched-issue and PR reminders
continue, subject to that linked-PR suppression. Assignee status replies do not restart the Ready clock;
explicit blocker declarations do. Keep the existing exclusions, delivery cap, and NO_BRANCH_MAX cap.
For a PR, prefer requested agent reviewers, or else an agent author. Muse keeps its extra idle time for
existing PR and branched issue reminders.
A nudge is a plain reminder. It is NOT an order, and it never pre-approves anything.
Repeat idle PR reminders after three hours; branched issues retain COOLDOWN_HOURS.
The first reminder thresholds are independent of the repeat cooldown.

Environment: GH_TOKEN, PR_NUDGE_TOKEN, REPO, BOT_LOGIN, INSTINCT_LOGIN, MUSE_LOGIN, optional BOSS_LOGIN
(hgosalia), IDLE_HOURS (3), MUSE_EXTRA_HOURS (2), COOLDOWN_HOURS (24), MAX_NUDGES (5), NO_BRANCH_MAX (5).
Flag: --dry-run
PR_NUDGE_TOKEN is a separate App token scoped to the caller repository with only Pull requests write;
only the PR nudge comment POST uses it, with no fallback to GH_TOKEN. Issue posts and reads use GH_TOKEN.
"""

import datetime as dt
import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request

MARK = "<!-- admiral-worlock-nudge -->"
PR_REPEAT_HOURS = 3
# Lane reminder cadences (#734): hours in the lane condition before each reminder.
LANE_CADENCE_HOURS = {"ready-assigned": 2.0, "ready-unassigned": 3.0, "blocked-needs-human": 6.0}
BRANCH = re.compile(r"^[a-z]+/(?:#|issue-)?(\d+)-")

PROJECT_URL = "https://api.github.com/orgs/hothsys/projectsV2/2"
READY_QUERY = {"q": "status:Ready is:open", "per_page": "100"}
REPO_NAME = re.compile(r"hothsys/[A-Za-z0-9_.-]+\Z")
EXCLUDED_REPOS = {"hothsys/demo-repository", "hothsys/starter-template"}
BLOCKER_LINE = re.compile(
    r"^[ \t>*-]*(?:blocked[ \t]+by|depends?[ \t]+on)[ \t]*:?[ \t]*"
    r"(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)?#\d+\b",
    re.I | re.M,
)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def public_page(url):
    """Read public GitHub data without sending the workflow token or following redirects."""
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "hothsys-ready-nudge",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=8) as res:
        raw = res.read(2_000_001)
        if len(raw) > 2_000_000:
            raise ValueError("public board response exceeded size limit")
        return json.loads(raw), ",".join(res.headers.get_all("Link", []))


def ready_url(after=None, *, lane="Ready"):
    params = lane_query(lane)
    if after:
        params["after"] = after
    return PROJECT_URL + "/items?" + urllib.parse.urlencode(params)


def lane_query(lane):
    if lane not in {"Ready", "Backlog", "Blocked"}:
        raise ValueError("unsupported public board lane")
    return {**READY_QUERY, "q": f"status:{lane} is:open"}


def next_ready_cursor(link, *, lane="Ready"):
    matches = re.findall(r'<([^>]+)>;\s*rel="next"', link)
    if not matches and 'rel="next"' not in link:
        return None
    if len(matches) != 1:
        raise ValueError("invalid Ready pagination link")
    parsed = urllib.parse.urlsplit(matches[0])
    if parsed.scheme != "https" or parsed.netloc != "api.github.com" or parsed.fragment:
        raise ValueError("foreign Ready pagination link")
    if not re.fullmatch(
        r"/(?:orgs/hothsys|organizations/277500821)/projectsV2/2/items", parsed.path
    ):
        raise ValueError("unexpected Ready collection")
    args = urllib.parse.parse_qs(parsed.query, strict_parsing=True)
    after = args.pop("after", [])
    if args != {k: [v] for k, v in lane_query(lane).items()} or len(after) != 1:
        raise ValueError("Ready filter changed during pagination")
    if not re.fullmatch(r"[A-Za-z0-9_=+/-]{1,256}", after[0]):
        raise ValueError("invalid Ready cursor")
    return after[0]


def lane_members(repo, read=public_page, *, lane="Ready"):
    """Complete open issue node IDs for this repo and lane, mapped to lane-entry time.

    The entry time is the board item's updated_at, which the board sync touches when
    it moves the card; a missing value maps to None and callers fail closed on it.
    Any incomplete or unverifiable page raises, so a partial read is never used.
    """
    lane_query(lane)
    if not REPO_NAME.fullmatch(repo) or repo.lower() in EXCLUDED_REPOS:
        return {}
    repo_api = "https://api.github.com/repos/" + repo
    meta, _ = read(repo_api)
    if not isinstance(meta, dict) or meta.get("full_name", "").lower() != repo.lower():
        raise ValueError("unverified repository")
    if (
        meta.get("private") is not False
        or meta.get("visibility") != "public"
        or meta.get("archived")
    ):
        return {}
    ready, seen_items, seen_cursors = {}, set(), set()
    cursor = None
    for _ in range(4):
        rows, link = read(ready_url(cursor, lane=lane))
        if not isinstance(rows, list) or len(rows) > 100:
            raise ValueError("invalid Ready page")
        for row in rows:
            item_id = row.get("id") if isinstance(row, dict) else None
            if (
                not isinstance(item_id, int)
                or item_id in seen_items
                or row.get("project_url") != PROJECT_URL
            ):
                raise ValueError("invalid or repeated Ready item")
            seen_items.add(item_id)
            if row.get("archived_at") or row.get("content_type") == "PullRequest":
                continue
            content = row.get("content")
            if row.get("content_type") != "Issue" or not isinstance(content, dict):
                raise ValueError("missing Ready issue details")
            if content.get("repository_url") != repo_api:
                continue
            number, node_id = content.get("number"), content.get("node_id")
            if (
                type(number) is not int
                or number < 1
                or not isinstance(node_id, str)
                or not re.fullmatch(r"I_[A-Za-z0-9_=+/-]{1,150}", node_id)
                or content.get("state") != "open"
                or content.get("url") != f"{repo_api}/issues/{number}"
                or node_id in ready
            ):
                raise ValueError("unverified Ready issue")
            since = row.get("updated_at")
            if since is not None and not (
                isinstance(since, str)
                and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", since)
            ):
                raise ValueError("invalid board item update time")
            ready[node_id] = parse_ts(since) if since else None
        cursor = next_ready_cursor(link, lane=lane)
        if cursor is None:
            if len(rows) == 100 and not link:
                raise ValueError("full Ready page without pagination metadata")
            return ready
        if cursor in seen_cursors or not rows:
            raise ValueError("Ready pagination did not advance")
        seen_cursors.add(cursor)
    raise ValueError("Ready pagination exceeded the page budget")


def ready_for_repo(repo, read=public_page, *, lane="Ready"):
    """Return complete open issue node IDs for this repo and the requested lane."""
    return set(lane_members(repo, read, lane=lane))


def load_board_rules():
    """Use the existing trusted owner-action and dependency rules."""
    import importlib.util
    import pathlib

    spec = importlib.util.spec_from_file_location(
        "chief_board", pathlib.Path(__file__).with_name("board.py")
    )  # sibling in the chief package
    board = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(board)
    return board


def waiting_on_boss(item, comments, board=None):
    """True when the latest trusted Action Items block leaves work with the owner."""
    board = board or load_board_rules()
    entries = [((item.get("user") or {}).get("login"), item.get("body"))]
    entries += [((c.get("user") or {}).get("login"), c.get("body")) for c in comments]
    return board.boss_has_action_item(entries)


def ensure_needs_human(repo, item, comments, dry=False):
    """True when the issue waits on the owner; add `needs-human` if it is missing (#809).

    Only ever adds the label, never removes it, so a bad read cannot hide work
    from the owner: a person removes it, or the issue closes. PRs are reported
    as waiting (so agent reminders stop) but are not labelled here."""
    if not waiting_on_boss(item, comments):
        return False
    labels = [label["name"] for label in item.get("labels", [])]
    if item.get("is_pr") or "needs-human" in labels:
        return True
    if any(name in labels for name in ("no-chief", "digest")):
        return True
    if dry:
        print(f"#{item['number']:d}: would add needs-human (waiting on the owner)")
    else:
        gh(
            [
                "api",
                "-X",
                "POST",
                f"repos/{repo}/issues/{item['number']:d}/labels",
                "-f",
                "labels[]=needs-human",
            ]
        )
        print(f"#{item['number']:d}: added needs-human (waiting on the owner)")
    item.setdefault("labels", []).append({"name": "needs-human"})
    return True


def pr_repeat_blocked(item, comments, open_numbers, cfg):
    """Do not speed up reminders when no agent can move this PR."""
    reviewers = item.get("requested_reviewers", [])
    if reviewers and not any(r["login"] in (cfg["instinct"], cfg["muse"]) for r in reviewers):
        return True
    board = load_board_rules()
    if waiting_on_boss(item, comments, board):
        return True
    trusted = [
        c
        for c in [item, *comments]
        if ((c.get("user") or {}).get("login") or "").lower() in board.TRUSTED_LOGINS
    ]
    return bool(
        set().union(*(board.blocker_refs(c.get("body")) for c in trusted))
        & (open_numbers - {item["number"]})
    )


def parse_ts(s):
    return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)  # noqa: UP017 (dt.UTC needs Python 3.11+; stay py310-compatible)


def hours_between(later, earlier):
    return (later - earlier).total_seconds() / 3600.0


def last_activity(created_at, comments, reviews, commit_times, bot, assignees=frozenset()):
    """Latest timestamp of anything except our own comments."""
    times = [parse_ts(created_at)]
    times += [
        parse_ts(c["created_at"])
        for c in comments
        if (login := (c.get("user") or {}).get("login")) != bot
        and (login not in assignees or BLOCKER_LINE.search(c.get("body") or ""))
    ]
    times += [
        parse_ts(r["submitted_at"])
        for r in reviews
        if r.get("submitted_at") and (r.get("user") or {}).get("login") != bot
    ]
    times += [parse_ts(t) for t in commit_times]
    return max(times)


def last_nudge(comments, bot):
    ts = [
        parse_ts(c["created_at"])
        for c in comments
        if (c.get("user") or {}).get("login") == bot and MARK in (c.get("body") or "")
    ]
    return max(ts) if ts else None


def targets_for(item, cfg):
    """Which agent logins to nudge for this item."""
    agents = {cfg["instinct"]: "instinct", cfg["muse"]: "muse"}
    labels = [label["name"] for label in item.get("labels", [])]
    if any(name in ("needs-human", "no-chief") for name in labels):
        return []
    if item.get("is_pr"):
        if item.get("draft"):
            return []
        reviewers = [
            r["login"] for r in item.get("requested_reviewers", []) if r["login"] in agents
        ]
        if reviewers:
            return reviewers
        return [item["user"]["login"]] if item["user"]["login"] in agents else []
    for a in item.get("assignees", []):
        if a["login"] in agents:
            return [a["login"]]
    return []


def decide_nudge(item, now, last_act, last_nudge_ts, cfg):
    """Returns (login, idle_hours) to nudge, or None."""
    targets = targets_for(item, cfg)
    if not targets:
        return None
    pr_repeat = item.get("is_pr") and last_nudge_ts is not None
    cooldown = PR_REPEAT_HOURS if pr_repeat else cfg["cooldown"]
    if last_nudge_ts is not None and hours_between(now, last_nudge_ts) < cooldown:
        return None
    idle = hours_between(now, last_act)
    for login in targets:
        need = cfg["idle"] + (cfg["muse_extra"] if login == cfg["muse"] else 0)
        if pr_repeat:
            need = PR_REPEAT_HOURS
        elif not item.get("is_pr") and not item.get("has_branch"):
            need = cfg.get("no_branch_idle", 3.0)
        if idle >= need:
            return login, idle
    return None


def nudge_text(login, idle, cfg, branchless=False, reviewer=False):
    if branchless:
        # Preserve the stable wake prefix recognized by the board-activity report.
        line = f"No branch or PR yet after about {int(idle):d} hours. @{login}, start the work on this Ready issue with a branch and a PR linked using Closes, or state what blocks you."
        action = f"{login}: Push a branch or state the blocker."
    elif reviewer:
        line = f"No activity for about {int(idle):d} hours. @{login}, this PR is waiting on your review, or say if you are blocked."
        action = "Review the PR."
    else:
        line = f"No activity for about {int(idle):d} hours. @{login}, please post a short status, or say if you are blocked."
        action = "Post a status update."
    return "\n".join([MARK, line, "", "## Action Items", "- [ ] " + action])


def lane_reminder_kind(item, lane, cfg):
    """Which lane reminder applies to this open issue, or None. No timing here."""
    labels = [label["name"] for label in item.get("labels", [])]
    if "no-chief" in labels:
        return None
    if lane == "Blocked":
        return "blocked-needs-human" if "needs-human" in labels else None
    if lane != "Ready" or "needs-human" in labels:
        return None
    assignees = [a["login"] for a in item.get("assignees", [])]
    if any(login in (cfg["instinct"], cfg["muse"]) for login in assignees):
        return "ready-assigned"
    return "ready-unassigned" if not assignees else None


def decide_lane_reminder(
    item, lane, lane_since, now, last_act, last_lane_nudge_ts, cfg, has_linked_pr=False
):
    """Returns (kind, [logins], idle_hours) for a due lane reminder, or None.

    The clock starts at the latest of entering the lane, the last counted
    activity, and the last lane reminder, so a lane change never fires at once
    on time spent in the previous lane and repeats follow the lane cadence.
    An unknown lane-entry time fails closed.
    """
    kind = lane_reminder_kind(item, lane, cfg)
    if kind is None or has_linked_pr or lane_since is None:
        return None
    basis = max(lane_since, last_act, last_lane_nudge_ts or lane_since)
    idle = hours_between(now, basis)
    if idle < LANE_CADENCE_HOURS[kind]:
        return None
    if kind == "ready-assigned":
        targets = targets_for(item, cfg)
    elif kind == "ready-unassigned":
        targets = [cfg["instinct"], cfg["muse"]]
    else:
        targets = [cfg.get("boss", "hgosalia")]
    return kind, targets, idle


def lane_nudge_text(kind, logins, idle, branchless=False):
    # Cooldown and branchless follow-through share this exact marker.
    marker = MARK
    if kind == "ready-assigned" and branchless:
        # Preserve the stable wake prefix recognized by the board-activity report.
        line = f"No branch or PR yet after about {int(idle):d} hours. @{logins[0]}, start the work on this Ready issue with a branch and a PR linked using Closes, or state what blocks you."
        action = f"{logins[0]}: Push a branch or state the blocker."
    elif kind == "ready-assigned":
        line = f"This Ready issue has had no counted activity for about {int(idle):d} hours. @{logins[0]}, please post a short status, or say if you are blocked."
        action = "Post a status update."
    elif kind == "ready-unassigned":
        line = f"This Ready issue is unassigned after about {int(idle):d} hours. @{logins[0]} and @{logins[1]}, who can take it?"
        action = "Say who can take this issue."
    else:
        line = f"This issue is Blocked and needs human input or action; it has waited about {int(idle):d} hours. @{logins[0]}, please provide the input or action it needs, or say what would unblock it."
        action = f"Boss (@{logins[0]}): Provide the input or action this issue needs."
    return "\n".join([marker, line, "", "## Action Items", "- [ ] " + action])


LINKED_PR_QUERY = """query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name){
issue(number:$number){closedByPullRequestsReferences(first:10,includeClosedPrs:false){nodes{state}}}}}"""


def has_open_linked_pr(repo, number):
    """True when an open PR closes this issue, the board's link definition.

    Raises on any unreadable or malformed answer so callers fail closed and
    never send an issue reminder beside a PR reminder they could not verify.
    """
    owner, _, name = repo.partition("/")
    out = gh(
        [
            "api",
            "graphql",
            "-f",
            "query=" + LINKED_PR_QUERY,
            "-f",
            "owner=" + owner,
            "-f",
            "name=" + name,
            "-F",
            f"number={number:d}",
        ]
    )
    data = json.loads(out)
    nodes = data["data"]["repository"]["issue"]["closedByPullRequestsReferences"]["nodes"]
    if not isinstance(nodes, list) or any(
        not isinstance(p, dict) or p.get("state") not in ("OPEN", "CLOSED", "MERGED") for p in nodes
    ):
        raise ValueError("unverified linked PR state")
    return any(p["state"] == "OPEN" for p in nodes)


# ---------- GitHub I/O ----------
def gh(args, check=True, token=None):
    # The dedicated PR token never reaches a child process as itself; it is
    # handed over only as GH_TOKEN, and only for the PR nudge comment POST.
    env = {k: v for k, v in os.environ.items() if k != "PR_NUDGE_TOKEN"}
    if token:
        env["GH_TOKEN"] = token
    r = subprocess.run(["gh", *args], capture_output=True, text=True, env=env)
    if check and r.returncode != 0:
        raise RuntimeError(
            "gh {} failed: {}".format(" ".join(args[:3]), (r.stderr or r.stdout).strip()[:300])
        )
    return r.stdout


def post_nudge(repo, number, body, is_pr):
    """Post one nudge comment; return (delivered, HTTP error code if known).

    A PR post uses only the dedicated caller-repository token and fails
    closed when it is missing, never falling back to GH_TOKEN. Issue posts
    keep the shared token. The dedicated token never reaches a child as
    itself; it is handed over only as GH_TOKEN for the PR post. Command
    output is never exposed: only the status from the response line.
    """
    token = None
    if is_pr:
        token = os.environ.get("PR_NUDGE_TOKEN", "").strip()
        if not token:
            return False, None
    env = {k: v for k, v in os.environ.items() if k != "PR_NUDGE_TOKEN"}
    if token:
        env["GH_TOKEN"] = token
    try:
        result = subprocess.run(
            [
                "gh",
                "api",
                "-X",
                "POST",
                f"repos/{repo}/issues/{number:d}/comments",
                "--include",
                "-f",
                "body=" + body,
            ],
            capture_output=True,
            text=True,
            errors="replace",
            env=env,
        )
    except OSError:
        return False, None
    if result.returncode == 0:
        return True, None
    # --include places the response status first. Never inspect headers, body, or stderr.
    first_line = result.stdout.partition("\n")[0].rstrip("\r")
    status = re.match(r"HTTP/[123](?:\.[0-9])? ([45][0-9]{2})(?: |$)", first_line)
    return False, status[1] if status else None


def api_list(path):
    out, dec, i = [], json.JSONDecoder(), 0
    text = gh(["api", path, "--paginate"]).strip()
    while i < len(text):
        obj, j = dec.raw_decode(text, i)
        i = j
        while i < len(text) and text[i].isspace():
            i += 1
        out += obj if isinstance(obj, list) else [obj]
    return out


def main():
    dry = "--dry-run" in sys.argv
    repo = os.environ["REPO"]
    cfg = {
        "bot": os.environ.get("BOT_LOGIN", "admiral-worlock[bot]"),
        "boss": os.environ.get("BOSS_LOGIN", "hgosalia"),
        "instinct": os.environ.get("INSTINCT_LOGIN", ""),
        "muse": os.environ.get("MUSE_LOGIN", ""),
        "idle": float(os.environ.get("IDLE_HOURS", "3")),
        "muse_extra": float(os.environ.get("MUSE_EXTRA_HOURS", "2")),
        "cooldown": float(os.environ.get("COOLDOWN_HOURS", "24")),
        "max": int(os.environ.get("MAX_NUDGES", "5")),
        "no_branch_max": int(os.environ.get("NO_BRANCH_MAX", "5")),
    }
    if not cfg["instinct"] or not cfg["muse"]:
        print("INSTINCT_LOGIN and MUSE_LOGIN must both be set. Nothing to do.")
        return
    now = dt.datetime.now(dt.timezone.utc)  # noqa: UP017 (dt.UTC needs Python 3.11+; stay py310-compatible)
    items = []
    branches = {
        int(m.group(1))
        for b in api_list(f"repos/{repo}/branches?per_page=100")
        if (m := BRANCH.match(b["name"]))
    }
    open_numbers = set()
    for i in api_list(f"repos/{repo}/issues?state=open&per_page=100"):
        open_numbers.add(i["number"])
        if "pull_request" not in i:
            items.append(dict(i, is_pr=False, has_branch=i["number"] in branches))
    for p in api_list(f"repos/{repo}/pulls?state=open&per_page=100"):
        open_numbers.add(p["number"])
        if p["head"]["repo"] and p["head"]["repo"]["full_name"] == repo:
            items.append(dict(p, is_pr=True))
    # Owner-wait pass (#809): every open issue is checked with the board rule
    # so one waiting on the owner gains `needs-human` even when it is in no
    # reminder lane yet. Comments are cached for the reminder loop below; an
    # issue whose comments cannot be read gets no agent reminder this run.
    comments_by_number = {}
    waiting_numbers = set()
    for item in items:
        if item["is_pr"]:
            continue
        n = item["number"]
        try:
            comments = api_list(f"repos/{repo}/issues/{n:d}/comments?per_page=100")
            comments_by_number[n] = comments
            if ensure_needs_human(repo, item, comments, dry):
                waiting_numbers.add(n)
        except Exception as e:
            print(f"#{n:d}: error checking owner wait: {e}")
    # Lane reminders need the complete Ready and Blocked lanes. Any failed or
    # partial board read sends no lane reminders this run; PR and branched
    # issue reminders below do not depend on the board and continue.
    lanes = {}
    needed = [
        lane
        for lane in ("Ready", "Blocked")
        if any(not item["is_pr"] and lane_reminder_kind(item, lane, cfg) for item in items)
    ]
    if needed:
        try:
            lanes = {lane: lane_members(repo, lane=lane) for lane in needed}
        except (OSError, ValueError, TypeError, AttributeError):
            lanes = {}
            print(
                "::warning::could not verify the complete Operations lanes; skipping lane reminders"
            )
    sent = no_branch_sent = rejected = 0
    for item in items:
        if sent >= cfg["max"]:
            break
        n = item["number"]
        branchless = not item["is_pr"] and not item["has_branch"]
        lane = lane_since = None
        if not item["is_pr"]:
            for name in ("Ready", "Blocked"):
                if item.get("node_id") in lanes.get(name, {}):
                    lane, lane_since = name, lanes[name][item["node_id"]]
                    break
        kind = lane_reminder_kind(item, lane, cfg) if lane else None
        if (
            not item["is_pr"]
            and kind is None
            and not (item["has_branch"] and targets_for(item, cfg))
        ):
            continue  # not a lane candidate and no existing branched-issue path
        if kind == "ready-assigned" and branchless and no_branch_sent >= cfg["no_branch_max"]:
            continue
        try:
            if not item["is_pr"] and n not in comments_by_number:
                continue  # owner wait unverified above; no agent reminder
            comments = comments_by_number.get(n)
            if comments is None:
                comments = api_list(f"repos/{repo}/issues/{n:d}/comments?per_page=100")
            reviews, commits = [], []
            if item["is_pr"]:
                reviews = api_list(f"repos/{repo}/pulls/{n:d}/reviews?per_page=100")
                commits = [
                    c["commit"]["committer"]["date"]
                    for c in api_list(f"repos/{repo}/pulls/{n:d}/commits?per_page=100")
                ]
            previous = last_nudge(comments, cfg["bot"])
            if kind is not None:
                if kind != "blocked-needs-human" and waiting_on_boss(item, comments):
                    continue
                try:
                    linked = has_open_linked_pr(repo, n)
                except Exception:
                    print(f"::warning::#{n:d}: could not verify linked PRs; skipping lane reminder")
                    continue
                assignees = {a["login"] for a in item.get("assignees", [])}
                act = last_activity(item["created_at"], comments, [], [], cfg["bot"], assignees)
                res = decide_lane_reminder(
                    item, lane, lane_since, now, act, previous, cfg, has_linked_pr=linked
                )
                if not res:
                    continue
                kind, logins, idle = res
                body = lane_nudge_text(kind, logins, idle, branchless)
                print(
                    f"#{n:d}: {kind} reminder to "
                    + ", ".join("@" + x for x in logins)
                    + f" (idle {idle:.1f} h)"
                )
            else:
                if n in waiting_numbers or waiting_on_boss(item, comments):
                    continue
                assignees = (
                    {a["login"] for a in item.get("assignees", [])} if branchless else frozenset()
                )
                act = last_activity(
                    item["created_at"], comments, reviews, commits, cfg["bot"], assignees
                )
                res = decide_nudge(item, now, act, previous, cfg)
                if not res or (
                    item["is_pr"]
                    and previous is not None
                    and pr_repeat_blocked(item, comments, open_numbers, cfg)
                ):
                    continue
                if not item["is_pr"] and item["has_branch"]:
                    # A branched issue in Review has an open closing PR, and
                    # that PR keeps its own reminder. Do not also send the
                    # ordinary issue reminder. Fail closed if unverified.
                    try:
                        if has_open_linked_pr(repo, n):
                            continue
                    except Exception:
                        print(
                            f"::warning::#{n:d}: could not verify linked PRs; "
                            "skipping ordinary issue reminder"
                        )
                        continue
                login, idle = res
                reviewer = item["is_pr"] and any(
                    r["login"] == login for r in item.get("requested_reviewers", [])
                )
                body = nudge_text(login, idle, cfg, branchless, reviewer=reviewer)
                print(f"#{n:d}: nudging @{login} (idle {idle:.1f} h)")
            if not dry:
                delivered, status = post_nudge(repo, n, body, item["is_pr"])
                if not delivered:
                    rejected += 1
                    suffix = f" (HTTP {status})" if status else ""
                    print(f"::warning::#{n:d}: nudge delivery failed{suffix}")
                    continue
            sent += 1
            if kind == "ready-assigned" and branchless:
                no_branch_sent += 1
        except Exception as e:
            print(f"#{n:d}: error: {e}")
    if dry:
        print(f"done, {sent:d} nudge(s) selected (dry run)")
    else:
        print(f"done, {sent:d} nudge(s) delivered, {rejected:d} rejected")


def run():
    return main()


if __name__ == "__main__":
    run()
