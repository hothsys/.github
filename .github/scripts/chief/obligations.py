"""Stage 4 reminders for verified open work: one rung per outstanding obligation.

No model. Same per-thread lock as the retry controller. Existing idle reminders
still cover routine Ready issues; the ladder covers owed Action Items and red CI.
"""

import re
from datetime import datetime, time, timedelta, timezone
from hashlib import sha256
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
BOT = "admiral-worlock[bot]"
BOSS = "hgosalia"
MARK = re.compile(r"<!-- stage4-obligation key=([0-9a-f]{64}) rung=([123]) -->")
ACTION = re.compile(r"^\s*[-*]\s+\[ \]\s+@([\w-]+)\s*:?[ \t]+(.+?)\s*$")
HEADING = re.compile(r"^\s*#{1,6}\s+action items\s*$", re.I)
ANY_HEADING = re.compile(r"^\s*#{1,6}\s+")
BLOCKER = re.compile(
    r"\b(?:blocked by\s+\S*#\d+|still blocked|waiting on (?:runner|review|the owner)|by design)\b",
    re.I,
)
CLEAR = re.compile(
    r"(?:https://github\.com/[\w.-]+/[\w.-]+/(?:pull/\d+|commit/[0-9a-f]{7,40}|actions/runs/\d+)|\b(?:fixed|resolved|answered|verified|implemented)\s+\S+)",
    re.I,
)


def moment(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def working_hours(start, end):
    if start >= end:
        return 0
    start, end = start.astimezone(ET), end.astimezone(ET)
    day, total = start.date(), 0.0
    while day <= end.date():
        lo = max(start, datetime.combine(day, time(7), ET))
        hi = min(end, datetime.combine(day, time(21), ET))
        total += max(0, (hi - lo).total_seconds())
        day += timedelta(days=1)
    return total / 3600


def parse_actions(body):
    result = None
    inside, fence = False, False
    for line in (body or "").splitlines():
        if line.strip().startswith("```"):
            fence = not fence
            continue
        if fence:
            continue
        if HEADING.match(line):
            result, inside = {}, True
            continue
        if ANY_HEADING.match(line):
            inside = False
        if inside and (match := ACTION.fullmatch(line)):
            result[match[1].casefold()] = " ".join(match[2].split())
    return result


def key_for(*parts):
    return sha256("\n".join(parts).encode()).hexdigest()


def outstanding_ask(issue, comments, reviews, agents):
    entries = [issue, *comments, *reviews]
    seen = {}
    by_author = {}
    valid = agents | {BOSS}
    for item in sorted(entries, key=lambda i: i.get("submitted_at") or i.get("created_at") or ""):
        who = ((item.get("user") or {}).get("login") or "").casefold()
        ts = item.get("submitted_at") or item.get("created_at")
        if who not in valid or not ts:
            continue
        when = moment(ts)
        by_author.setdefault(who, []).append((when, item))
        asks = parse_actions(item.get("body"))
        if asks is not None:
            # Only the latest Action Items from each requester count. Repeating
            # the same ask cannot restart the clock.
            current = seen.get(who, {})
            seen[who] = {
                target: (
                    text,
                    current[target][1]
                    if target in current and text.casefold() == current[target][0].casefold()
                    else when,
                )
                for target, text in asks.items()
            }
    candidates = []
    for requester, asks in seen.items():
        if BOSS in asks:
            continue
        for target, (text, since) in asks.items():
            if target not in agents or requester == target:
                continue
            later = [item for at, item in by_author.get(target, []) if at > since]
            if any(
                item.get("state") in {"APPROVED", "CHANGES_REQUESTED"}
                or CLEAR.search(item.get("body") or "")
                or BLOCKER.search(item.get("body") or "")
                for item in later
            ):
                continue
            candidates.append(
                (
                    since,
                    target,
                    key_for("ask", requester, target, text.casefold(), since.isoformat()),
                    "answer the open Action Item or say what blocks it",
                )
            )
    return min(candidates) if candidates else None


def red_obligation(api, issue):
    # Import lazily because the retry entrypoint is also run directly.
    import rerun

    if not issue.get("pull_request"):
        return None
    pr = api.get(f"pulls/{issue['number']}")
    author = ((pr.get("user") or {}).get("login") or "").casefold()
    if author not in api.agents or not rerun.pr_ok(pr, api.repo):
        return None
    head = pr["head"]["sha"]
    runs = api.rows(f"actions/runs?event=pull_request&head_sha={head}", "workflow_runs")
    latest = {}
    for run in sorted(runs, key=lambda item: item.get("created_at") or "", reverse=True):
        latest.setdefault(run.get("workflow_id"), run)
    eligible = []
    for run in latest.values():
        if not rerun.run_ok(run, pr, api.repo) or run.get("conclusion") not in (
            rerun.FAILURE | {"cancelled"}
        ):
            continue
        graph = rerun.workflow_graph(api, pr, run)
        if not any(rerun.eligible(api, graph, run, j) for j in rerun.jobs_for(api, run)):
            continue
        since = moment(run["updated_at"])
        eligible.append(
            (
                since,
                author,
                key_for("ci", head, str(run["id"]), str(run["run_attempt"])),
                "act on verified red CI on the current commit",
            )
        )
    return min(eligible) if eligible else None


def branchless_obligation(api, issue, comments):
    if issue.get("pull_request"):
        return None
    number = issue["number"]
    actors = [((u.get("login") or "").casefold()) for u in issue.get("assignees", [])]
    assigned = [actor for actor in actors if actor in api.agents]
    if len(assigned) != 1:
        return None
    target = assigned[0]
    idle = [
        moment(c["created_at"])
        for c in comments
        if (c.get("user") or {}).get("login") == BOT
        and (c.get("body") or "").startswith("<!-- admiral-worlock-nudge -->\nNo branch or PR yet")
    ]
    if len(idle) < 2:
        return None
    if any(
        ((c.get("user") or {}).get("login") or "").casefold() == target
        and (CLEAR.search(c.get("body") or "") or BLOCKER.search(c.get("body") or ""))
        for c in comments
        if c.get("created_at") and moment(c["created_at"]) >= min(idle)
    ):
        return None
    pattern = re.compile(rf"(?:^|/)issue-{number}(?:-|$)")
    if any(pattern.search(b.get("name", "")) for b in api.rows("branches")):
        return None
    # Existing nudge snapshots confirmed no branch/PR twice. A new PR can link the
    # issue without the naming convention; inspect the active PR descriptions too.
    if any(
        re.search(rf"(?i)\b(?:closes|fixes|resolves|part of)\s+#{number}\b", p.get("body") or "")
        for p in api.rows("pulls?state=open")
    ):
        return None
    first = sorted(idle)[1]
    return (
        first,
        target,
        key_for("branch", str(number), target, first.isoformat()),
        "start the assigned work or say what blocks it",
    )


def rung_for(hours):
    return 3 if hours >= 24 else 2 if hours >= 6 else 1 if hours >= 2 else 0


def message_for(target, peer, task, key, rung):
    marker = f"<!-- stage4-obligation key={key} rung={rung} -->"
    if rung == 3:
        body = f"This has been waiting at least 24 working hours for @{target} to {task}."
        action = f"- [ ] @{BOSS}: Decide the next step."
    else:
        body = f"@{target}, please {task}."
        action = f"- [ ] @{target}: Follow up on the step above."
        if rung == 2 and peer:
            action += f"\n- [ ] @{peer}: Help unblock this if you can."
    return f"<!-- admiral-worlock-nudge -->\n{marker}\n{body}\n\n## Action Items\n{action}"


def sweep(api, number, dry=False, now=None):
    now = now or datetime.now(timezone.utc)  # noqa: UP017 - keep Python 3.10 compatibility
    if not 7 <= now.astimezone(ET).hour < 21:
        return
    issue = api.get(f"issues/{number}")
    if issue.get("state") != "open" or {x["name"].casefold() for x in issue["labels"]} & {
        "hold",
        "needs-human",
        "no-chief",
        "digest",
        "on-hold",
        "do-not-merge",
    }:
        return
    comments = api.rows(f"issues/{number}/comments")
    reviews = api.rows(f"pulls/{number}/reviews") if issue.get("pull_request") else []
    ask = outstanding_ask(issue, comments, reviews, api.agents)
    ci = red_obligation(api, issue)
    idle = branchless_obligation(api, issue, comments)
    candidates = sorted(x for x in (ask, ci, idle) if x is not None)
    for since, target, key, task in candidates:
        rung = rung_for(working_hours(since, now))
        previous = [
            int(m[2])
            for c in comments
            if (c.get("user") or {}).get("login") == BOT
            for line in (c.get("body") or "").splitlines()[:2]
            if (m := MARK.fullmatch(line)) and m[1] == key
        ]
        if not rung or rung <= max(previous, default=0):
            continue
        peer = next(iter(sorted(api.agents - {target})), None)
        if not dry:
            live = api.get(f"issues/{number}")
            if live.get("state") != "open" or live.get("updated_at") != issue.get("updated_at"):
                return
            api.comment(number, message_for(target, peer, task, key, rung))
            if rung == 3:
                api.hold(number)
        print(f"{'would post' if dry else 'posted'} obligation rung {rung} on #{number}")
        return
