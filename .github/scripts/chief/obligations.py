"""Stage 4 reminders for verified open work: one rung per outstanding obligation.

No model. Same per-thread lock as the retry controller. Existing idle reminders
still cover routine Ready issues; the ladder covers owed Action Items and red CI.
"""

import json
import re
from datetime import datetime, time, timedelta, timezone
from hashlib import sha256
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
BOT = "admiral-worlock[bot]"
BOSS = "hgosalia"
MARK = re.compile(r"<!-- stage4-obligation key=([0-9a-f]{64}) rung=([123]) -->")
ACTION = re.compile(r"^\s*[-*]\s+\[ \]\s+@([\w-]+)\s*:?[ \t]+(.+?)\s*$")
OPEN_ITEM = re.compile(r"^\s*[-*+]\s+\[ \]\s+")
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


def action_details(body):
    result, count = None, 0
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
        if inside and OPEN_ITEM.match(line):
            count += 1
            if match := ACTION.fullmatch(line):
                result[match[1].casefold()] = " ".join(match[2].split())
    return result, count


def parse_actions(body):
    return action_details(body)[0]


class ReplyLinks(HTMLParser):
    """Use GitHub's rendered links, not URLs copied into quotes, code, or labels."""

    excluded = ("blockquote", "pre", "code", "h1", "h2", "h3", "h4", "h5", "h6")

    def __init__(self):
        super().__init__()
        self.ignored = self.in_link = 0
        self.links = set()
        self.prose = False

    def handle_starttag(self, tag, attrs):
        if tag in self.excluded:
            self.ignored += 1
        if tag == "a":
            self.in_link += 1
            if not self.ignored:
                self.links.add(dict(attrs).get("href"))

    def handle_endtag(self, tag):
        if tag in self.excluded:
            self.ignored = max(0, self.ignored - 1)
        if tag == "a":
            self.in_link = max(0, self.in_link - 1)

    def handle_data(self, data):
        if not self.ignored and not self.in_link and any(ch.isalnum() for ch in data):
            self.prose = True


ASK_SNAPSHOT = """query($source:ID!,$reply:ID!){
  source:node(id:$source){... on Comment{body lastEditedAt}}
  reply:node(id:$reply){... on Comment{body bodyHTML}}
}"""


def linked_answer(issue, source, item):
    url, thread = source.get("html_url"), issue.get("html_url")
    body = item.get("body") or ""
    if not url or not thread or url not in body:
        return False
    if url != thread and not re.fullmatch(
        re.escape(thread) + r"#(?:issuecomment|pullrequestreview)-[1-9]\d*", url
    ):
        return False
    if action_details(source.get("body"))[1] != 1:
        return False
    source_id, item_id = source.get("node_id"), item.get("node_id")
    if not source_id or not item_id:
        return False
    original, reply = linked_snapshot(source_id, item_id)
    if (
        original.get("body") != source.get("body")
        or "lastEditedAt" not in original
        or original["lastEditedAt"] is not None
        or reply.get("body") != body
        or not isinstance(reply.get("bodyHTML"), str)
    ):
        return False
    links = ReplyLinks()
    links.feed(reply["bodyHTML"])
    return links.prose and url in links.links


def linked_snapshot(source_id, item_id):
    # REST updated_at also changes when an issue gets a comment or label. The
    # exact body snapshot and its edit time are needed to trust a mutable link.
    from rerun import gh

    result = json.loads(
        gh(
            "graphql",
            "-f",
            f"query={ASK_SNAPSHOT}",
            "-f",
            f"source={source_id}",
            "-f",
            f"reply={item_id}",
        )
    )
    if result.get("errors"):
        raise RuntimeError("could not verify the linked Action Item")
    return result["data"]["source"] or {}, result["data"]["reply"] or {}


def legacy_evidence(issue, item):
    if item.get("state") in {"APPROVED", "CHANGES_REQUESTED"}:
        return True
    body = item.get("body") or ""
    # A PR discussion anchor points to a comment or review, not a landed-work receipt.
    body = re.sub(r"https://github\.com/[\w.-]+/[\w.-]+/pull/\d+#[^\s)\]>,]+", "", body, flags=re.I)
    # The current PR is where the ask lives, not proof that work landed in a PR.
    thread = issue.get("html_url") or ""
    if re.fullmatch(r"https://github\.com/[\w.-]+/[\w.-]+/pull/\d+", thread):
        body = re.sub(re.escape(thread) + r"(?!\d)", "", body, flags=re.I)
    return bool(CLEAR.search(body) or BLOCKER.search(body))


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
            next_asks = {}
            for target, text in asks.items():
                old = current.get(target)
                if old and text.casefold() == old[0].casefold():
                    next_asks[target] = old
                else:
                    next_asks[target] = (text, when, item)
            seen[who] = next_asks
    candidates = []
    for requester, asks in seen.items():
        if BOSS in asks:
            continue
        for target, (text, since, source) in asks.items():
            if target not in agents or requester == target:
                continue
            later = [item for at, item in by_author.get(target, []) if at > since]
            if any(legacy_evidence(issue, item) for item in later) or any(
                linked_answer(issue, source, item) for item in later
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


def waiting_on_boss(issue, comments, reviews=()):
    """True when the latest trusted Action Items block leaves work with the owner.

    Reuses the board rule (#809) so 'Boss:', 'The Boss:' and '@hgosalia:' read
    the same way here as on the board, priority-only lines included."""
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location(
        "chief_board", Path(__file__).with_name("board.py")
    )
    board = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(board)
    entries = [((issue.get("user") or {}).get("login"), issue.get("body"))]
    later = sorted(
        [*comments, *reviews],
        key=lambda i: i.get("submitted_at") or i.get("created_at") or "",
    )
    entries += [((c.get("user") or {}).get("login"), c.get("body")) for c in later]
    return board.boss_has_action_item(entries)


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
    if waiting_on_boss(issue, comments, reviews):
        # The issue waits on the owner (#809): no agent follow-up, and make
        # sure it carries `needs-human` so the owner reminder carries it.
        # The label is only ever added here, never removed.
        if not issue.get("pull_request"):
            if dry:
                print(f"would add needs-human on #{number} (waiting on the owner)")
            else:
                try:
                    api.hold(number)
                except Exception:
                    print(f"::error::obligation needs-human label write failed on #{number}.")
                    raise
                print(f"added needs-human on #{number} (waiting on the owner)")
        return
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
            step = "comment"
            try:
                api.comment(number, message_for(target, peer, task, key, rung))
                if rung == 3:
                    step = "needs-human label"
                    api.hold(number)
            except Exception:
                print(f"::error::obligation {step} write failed on #{number}.")
                raise
        print(f"{'would post' if dry else 'posted'} obligation rung {rung} on #{number}")
        return
