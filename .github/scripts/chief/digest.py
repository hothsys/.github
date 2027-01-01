#!/usr/bin/env python3
"""Admiral Worlock digest: one repo's section of the daily Factory Digest. NO AI computes anything here.

Every number, title and bucket comes from the GitHub API. Closed items appear only under Merged.
Buckets: Merged (24h), Waiting on the Boss, Stuck (waiting on an agent, idle), No owner (open issues with no assignee),
Failing (newest run of each workflow on the default branch failed), Sweeps silent (no sweep run for 3h), In progress, Dependabot.
The section leads with what blocks: the script computes the blocking graph from explicit links only
(blocked-by relations in issue bodies, open PRs that close an issue), never from free text.
The section carries <!-- factory-digest:REPO --> and is upserted in place on the digest issue.

Environment: GH_TOKEN, REPO (owner/name), DIGEST_ISSUE_NUMBER, DIGEST_ISSUE_REPO (default hothsys/.github),
BOSS_LOGIN (hgosalia), optional IDLE_HOURS (24). Flags: --dry-run (print, do not post), --data-only (write the
section to DATA_FILE, default /tmp/digest-data.md, and do not post).
"""

import datetime as dt
import html
import json
import os
import re
import subprocess
import sys

NOW = dt.datetime.now(dt.timezone.utc)  # noqa: UP017 (dt.UTC needs Python 3.11+; stay py310-compatible)


def ts(s):
    return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)  # noqa: UP017 (dt.UTC needs Python 3.11+; stay py310-compatible)


def api(path, method="GET", body=None, paginate=True):
    cmd = (
        ["gh", "api", "-X", method, path] + (["--paginate"] if paginate else [])
        if method == "GET"
        else ["gh", "api", "-X", method, path, "--input", "-"]
    )
    # The one digest job reads every repo with a read-only token and writes
    # with a second token that only reaches the digest repo.
    write = os.environ.get("DIGEST_WRITE_TOKEN") if method != "GET" else None
    out = subprocess.run(
        cmd,
        input=json.dumps(body) if body is not None else None,
        capture_output=True,
        text=True,
        check=True,
        env=dict(os.environ, GH_TOKEN=write) if write else None,
    ).stdout
    if method != "GET":
        return json.loads(out) if out.strip() else None
    # --paginate prints one JSON array per page
    items, dec, i = [], json.JSONDecoder(), 0
    out = out.strip()
    while i < len(out):
        v, j = dec.raw_decode(out, i)
        items += v if isinstance(v, list) else [v]
        i = j
        while i < len(out) and out[i].isspace():
            i += 1
    return items


def title(s):
    return " ".join(s.split())[:90]


NUDGE_MARK = "admiral-worlock-nudge"


def action_block(body):
    """Text of the last Action Items block in body, or None when there is no heading. An empty heading gives ''."""
    if not body:
        return None
    idx = body.lower().rfind("action item")
    if idx < 0:
        return None
    return "\n".join(body[idx:].splitlines()[1:]).strip()


UNBLOCK_MARK = "admiral-worlock-unblock"
# A Boss comment answers his open item, except an Admiral command other than the ready words
# (for example "@admiral-worlock lane auto" hands the card back to automation; it answers nothing).
ANSWER_COMMANDS = {"ready", "queued", "unblocked"}


def boss_comment_answers(body):
    words = (body or "").strip().split()
    if not words or not words[0].lower().startswith("@admiral-worlock"):
        return True
    return len(words) > 1 and words[1].lower().strip(".!,") in ANSWER_COMMANDS


AGENT_LOGINS = {
    x.strip().lower()
    for x in os.environ.get("AGENT_LOGINS", "mindfazer,VetchTheSpy").split(",")
    if x.strip()
}


def last_action_item_is_boss(entries, boss):
    """True when a trusted account asked the Boss for something and he has not answered since.
    entries run oldest to newest as (login, body). Same rule as board.py boss_has_action_item:
    a block naming him on an open item opens the wait; only his own later comment, or the Admiral's
    marked "Unblocked." for his thumbs-up, clears it. An agent's later "None", dropped line or tick
    does not. Outside accounts and admiral nudges are ignored."""

    def open_item(body):
        block = action_block(body)
        return bool(block) and any(
            ("the boss" in ln.lower() or "@" + boss.lower() in ln.lower())
            and "[x]" not in ln.lower()
            for ln in block.splitlines()
        )

    waiting = False
    for login, body in entries:
        who = (login or "").lower()
        if who == boss.lower():
            if boss_comment_answers(body):
                waiting = open_item(body)
        elif who.removesuffix("[bot]") == "admiral-worlock" and UNBLOCK_MARK in (body or ""):
            waiting = False
        elif who in AGENT_LOGINS and body and NUDGE_MARK not in body and open_item(body):
            waiting = True
    return waiting


BLOCKED_BY_RE = re.compile(r"(?i)\bblocked[\s-]*by\s+#(\d+)|\bdepends?\s+on\s+#(\d+)")
CLOSES_RE = re.compile(r"(?i)\b(?:closes?|fixes?|resolves?)\s+#(\d+)")
# Same hold labels as the gate; a digest never recommends bypassing them, at any stage.
PR_HOLD_LABELS = {"hold", "on-hold", "do-not-merge", "no-chief"}
TRUSTED_REVIEW_ROLES = {"OWNER", "MEMBER", "COLLABORATOR"}
PR_BLOCKED_RE = re.compile(
    r"^(?:status: still on hold[^.\n]*, )?blocked (?:by|on):? #([1-9]\d*)\b", re.I | re.M
)


def pr_hold(pr, reviews):
    """A later approval clears only the same reviewer's outstanding changes request."""
    labels = pr.get("labels")
    if not isinstance(labels, list) or not all(
        isinstance(label, dict) and isinstance(label.get("name"), str) for label in labels
    ):
        return "label state unverified"
    names = {label["name"].casefold() for label in labels}
    if "needs-human" in names:
        return "owner decision needed"
    if names & PR_HOLD_LABELS:
        return "hold label"
    if not isinstance(reviews, list) or not all(isinstance(r, dict) for r in reviews):
        return "review state unverified"
    latest = {}
    for review in reviews:  # GitHub lists reviews in chronological order.
        state = review.get("state")
        if state not in {"APPROVED", "CHANGES_REQUESTED", "COMMENTED", "DISMISSED", "PENDING"}:
            return "review state unverified"
        if state not in {"APPROVED", "CHANGES_REQUESTED"}:
            continue
        actor = review.get("user") or {}
        login = actor.get("login")
        role = review.get("author_association")
        if not login or not role:
            return "review state unverified"
        if login == pr["user"]["login"] or role not in TRUSTED_REVIEW_ROLES:
            continue
        latest[login.casefold()] = state
    return "changes requested" if "CHANGES_REQUESTED" in latest.values() else ""


def pr_hold_note(repo, pr, hold, open_numbers):
    """Use only a current, explicit local prerequisite for a verified hold."""
    if hold not in {"hold label", "changes requested"} or not open_numbers:
        return hold
    try:
        comments = api(f"repos/{repo}/issues/{pr['number']}/comments?per_page=100")
    except (subprocess.CalledProcessError, OSError, ValueError):
        return hold
    for comment in reversed(comments):
        if not isinstance(comment, dict):
            return hold
        actor = comment.get("user") or {}
        login = actor.get("login")
        if not login or actor.get("type") == "Bot" or login.endswith("[bot]"):
            continue
        if (
            login != pr["user"]["login"]
            and comment.get("author_association") not in TRUSTED_REVIEW_ROLES
        ):
            continue
        references = {int(match) for match in PR_BLOCKED_RE.findall(comment.get("body") or "")}
        if len(references) == 1 and (number := next(iter(references))) in open_numbers:
            return f"{hold}; blocked on #{number}"
        break  # Do not revive a prerequisite from an older comment.
    return hold


def blocking_graph(open_issues, open_prs):
    """Explicit blocking links only, from the issue graph.

    Returns a list of dicts {issue, blocker, kind, blocker_assignees}. Kinds:
    blocked-by (the issue body says so), closes (an open PR closes the issue, so
    the issue waits on the PR). An epic is not listed as blocked by its own
    sub-issues: that is structure, not a blocker, and it filled the digest with
    noise.
    """
    by_number = {i["number"]: i for i in open_issues}
    blocked = []
    blocked_seen = set()

    def add_blocked(issue_n, blocker_label, kind, blocker_assignees):
        key = (issue_n, blocker_label, kind)
        if key in blocked_seen:
            return
        blocked_seen.add(key)
        blocked.append(
            {
                "issue": issue_n,
                "blocker": blocker_label,
                "kind": kind,
                "blocker_assignees": blocker_assignees,
            }
        )

    for i in open_issues:
        n = i["number"]
        body = i.get("body") or ""
        for m in BLOCKED_BY_RE.finditer(body):
            target = int(m.group(1) or m.group(2))
            if target in by_number and target != n:
                t = by_number[target]
                add_blocked(
                    n,
                    f"#{target} {title(t['title'])}",
                    "blocked-by",
                    [a["login"] for a in t.get("assignees", [])],
                )
    for p in open_prs:
        for m in CLOSES_RE.finditer(p.get("body") or ""):
            target = int(m.group(1))
            if target in by_number:
                add_blocked(
                    target,
                    f"PR #{p['number']} {title(p['title'])}",
                    "closes",
                    [p["user"]["login"]],
                )
    return blocked


FAIL_CONCLUSIONS = ("failure", "timed_out", "startup_failure")
SKIP_RUNS = ("PR Summary", "Dependabot Updates")
SWEEP_SILENT_H = 3


def failing_checks(repo):
    """Newest completed run of each workflow on the default branch, listed when it failed.
    Chief workflows (admiral-worlock-*) are skipped: sweeps are covered by silent_sweep()."""
    try:
        default = api(f"repos/{repo}", paginate=False)[0]["default_branch"]
        page = api(
            f"repos/{repo}/actions/runs?branch={default}&status=completed&per_page=100",
            paginate=False,
        )[0]
    except Exception:
        return [f"could not read the run status for {repo.split('/')[-1]}"]
    runs_by_name = {}
    for r in sorted(page.get("workflow_runs", []), key=lambda r: r["created_at"], reverse=True):
        name = r["name"]
        if name.startswith("admiral-worlock") or name in SKIP_RUNS:
            continue
        runs_by_name.setdefault(name, []).append(r)
    out = []
    for name, runs in runs_by_name.items():
        latest = runs[0]
        if latest["conclusion"] not in FAIL_CONCLUSIONS:
            continue
        streak = next(
            (i for i, r in enumerate(runs) if r["conclusion"] not in FAIL_CONCLUSIONS),
            len(runs),
        )
        label = f"{name} failed on {default} {latest['created_at'][:10]}"
        if streak >= 2:
            # #492: a repeat failure is an alert, not a line among many.
            label = (
                f"{name} failed {streak} runs in a row on {default}, repeated failure, needs a look"
            )
        out.append((label, latest["html_url"]))
    return out


def silent_sweep(repo):
    """One line when the repo's newest sweep run is older than SWEEP_SILENT_H hours, else an empty list."""
    try:
        page = api(
            f"repos/{repo}/actions/workflows/chief-sweep.yml/runs?per_page=1", paginate=False
        )[0]
    except Exception:
        return []
    runs = page.get("workflow_runs", [])
    if not runs:
        return []
    hours = (NOW - ts(runs[0]["created_at"])).total_seconds() / 3600
    return [f"last sweep run was {int(hours)}h ago"] if hours >= SWEEP_SILENT_H else []


def compute(repo, boss, idle_h):
    since = NOW - dt.timedelta(hours=24)
    stage = os.environ.get("CHIEF_STAGE", "")
    retry_holds = bool(re.fullmatch(r"[1-9][0-9]{0,2}", stage)) and int(stage) >= 4
    merged, waiting, stuck, active, dep_merged, dep_wait = [], [], [], [], [], []
    closed = api(f"repos/{repo}/pulls?state=closed&sort=updated&direction=desc&per_page=50")
    for p in closed:
        if p.get("merged_at") and ts(p["merged_at"]) >= since:
            (dep_merged if p["user"]["login"].startswith("dependabot") else merged).append(p)
    open_prs = api(f"repos/{repo}/pulls?state=open&per_page=100")
    open_rows = api(f"repos/{repo}/issues?state=open&per_page=100")
    open_numbers = {i["number"] for i in open_rows if not i.get("pull_request")}
    for p in open_prs:
        n = p["number"]
        try:
            reviews = api(f"repos/{repo}/pulls/{n}/reviews?per_page=100")
        except (subprocess.CalledProcessError, OSError, ValueError):
            reviews = None
        hold = pr_hold(p, reviews)
        decided = [
            r
            for r in (reviews if not hold else [])
            if r.get("state") in ("APPROVED", "CHANGES_REQUESTED")
        ]
        approved = bool(decided) and decided[-1]["state"] == "APPROVED"
        label = f"#{n} {title(p['title'])}"
        needs_human = retry_holds and hold == "owner decision needed"
        if needs_human:
            waiting.append(label + " (needs your review)")
        elif hold:
            label += f" ({pr_hold_note(repo, p, hold, open_numbers)})"
        if p["user"]["login"].startswith("dependabot"):
            dep_wait.append(label)
        elif needs_human:
            continue
        elif approved and not p.get("draft"):
            waiting.append(label + " (approved, needs your merge)")
        elif (NOW - ts(p["updated_at"])).total_seconds() / 3600 >= idle_h:
            stuck.append(
                label
                + f" (no activity for {int((NOW - ts(p['updated_at'])).total_seconds() // 3600)}h)"
            )
        else:
            active.append(label)
    open_issues, no_owner = [], []
    for i in open_rows:
        if i.get("pull_request") or any(
            label.get("name") == "digest" for label in i.get("labels", [])
        ):
            continue
        n = i["number"]
        label = f"#{n} {title(i['title'])}"
        comments = api(f"repos/{repo}/issues/{n}/comments?per_page=100") if i["comments"] else []
        open_issues.append(i)
        needs_human = any(
            label.get("name") == "needs-human" for label in i.get("labels", [])
        )  # the board shows these Blocked
        boss_turn = needs_human or last_action_item_is_boss(
            [((i.get("user") or {}).get("login"), i.get("body"))]
            + [((c.get("user") or {}).get("login"), c.get("body")) for c in comments],
            boss,
        )
        if (
            not i.get("assignees") and not boss_turn
        ):  # a Boss decision is already under Waiting on you
            no_owner.append(
                label + f" (open {int((NOW - ts(i['created_at'])).total_seconds() // 86400)}d)"
            )
        if boss_turn:
            waiting.append(label + " (his decision)")
        elif (NOW - ts(i["updated_at"])).total_seconds() / 3600 >= idle_h and i.get("assignees"):
            stuck.append(
                label
                + f" (no activity for {int((NOW - ts(i['updated_at'])).total_seconds() // 3600)}h)"
            )
    blocked = blocking_graph(open_issues, open_prs)
    return (
        merged,
        waiting,
        stuck,
        active,
        dep_merged,
        dep_wait,
        blocked,
        no_owner,
        failing_checks(repo),
        silent_sweep(repo),
    )


def section(repo, data):
    """Numbered sections with lettered items.

    Bare #N in a comment on another repo's issue links to hothsys/.github#N, not to this repo's #N,
    so every number is written as an explicit link to this repo. Items sit in an HTML ordered list
    (type a) because GitHub markdown has no lettered lists; markdown does not render inside HTML,
    so the links there are anchors, and titles are escaped.
    """
    (
        merged,
        waiting,
        stuck,
        active,
        dep_merged,
        dep_wait,
        blocked,
        no_owner,
        failing,
        silent,
    ) = data
    name = repo.split("/")[-1]

    # owner/repo#N links to the named repo; a bare #N links to this repo.
    REF = re.compile(r"(?<![\w./-])(?:([A-Za-z0-9][\w.-]*/[\w.-]+))?#(\d+)")

    def ref_url(m):
        return f"https://github.com/{m.group(1) or repo}/issues/{m.group(2)}"

    def html_item(s):
        if isinstance(s, tuple):  # (text, url): a linked item
            return f'{html.escape(s[0], quote=False)} (<a href="{html.escape(s[1])}">run</a>)'
        return REF.sub(
            lambda m: f'<a href="{ref_url(m)}">{m.group(0)}</a>', html.escape(s, quote=False)
        )

    def md_link(s):
        return REF.sub(lambda m: f"[{m.group(0)}]({ref_url(m)})", s)

    sections = []

    def add(head, items):
        n = len(sections) + 1
        if not items:
            sections.append(f"{n}. {head}: none")
            return
        sections.append(
            f'{n}. {head}:\n   <ol type="a">\n'
            + "\n".join(f"   <li>{html_item(i)}</li>" for i in items)
            + "\n   </ol>"
        )

    if blocked:
        add("Blocked", [f"#{b['issue']} blocked by {b['blocker']} ({b['kind']})" for b in blocked])
    add("Merged (24h)", [f"#{p['number']} {title(p['title'])}" for p in merged])
    add("Waiting on you", waiting)
    add("Stuck (waiting on an agent)", stuck)
    add("No owner", no_owner)
    add("Failing", failing)
    if silent:
        add("Sweeps silent", silent)
    if active:
        add("In progress", active)
    n = len(sections) + 1
    merged = ", ".join(md_link(f"#{p['number']:d}") for p in dep_merged) or "none"
    waiting = ", ".join(md_link(w) for w in dep_wait) or "none"
    sections.append(f"{n}. Dependabot: merged {merged}; waiting {waiting}")
    lines = [
        f"<!-- factory-digest:{name} -->",
        f"**{name}**",
        "",
        *sections,
    ]
    return "\n".join(lines)


def post_section(repo, boss, quiet=False):
    """Post one repo's section."""
    name = repo.split("/")[-1]
    if quiet:
        upsert_and_report(f"<!-- factory-digest:{name} -->\n**{name}**\n\nNo activity")
        return
    data = compute(repo, boss, float(os.environ.get("IDLE_HOURS", "24")))
    body = section(repo, data)
    if dry_run() == "--data-only":
        with open(os.environ.get("DATA_FILE", "/tmp/digest-data.md"), "w") as fh:
            fh.write(body + "\n")
        return
    upsert_and_report(body)


def upsert(body, name):
    issue_repo = os.environ.get("DIGEST_ISSUE_REPO", "hothsys/.github")
    num = os.environ["DIGEST_ISSUE_NUMBER"]
    marker = f"<!-- factory-digest:{name} -->"
    for c in api(f"repos/{issue_repo}/issues/{num}/comments?per_page=100"):
        if (c.get("user") or {}).get("login") == "admiral-worlock[bot]" and marker in (
            c.get("body") or ""
        ):
            api(f"repos/{issue_repo}/issues/comments/{c['id']}", "PATCH", {"body": body})
            return c["id"], "updated"
    c = api(f"repos/{issue_repo}/issues/{num}/comments", "POST", {"body": body})
    return c["id"], "created"


def dry_run():
    return next((f for f in ("--data-only", "--dry-run") if f in sys.argv), "")


def upsert_and_report(body):
    if dry_run():
        print(body)
        return None, "printed"
    name = body.split("factory-digest:", 1)[1].split(" -->", 1)[0]
    comment_id, action = upsert(body, name)
    print(f"{action} comment {comment_id}", flush=True)
    return comment_id, action


def main():
    repo, boss = os.environ["REPO"], os.environ.get("BOSS_LOGIN", "hgosalia")
    post_section(repo, boss, "--quiet" in sys.argv)


def run():
    """chief.py subcommand entry: identical to running chief-digest.py."""
    main()


if __name__ == "__main__":
    run()
