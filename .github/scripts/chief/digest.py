#!/usr/bin/env python3
"""Admiral Worlock digest: one repo's section of the daily Factory Digest. NO AI computes anything here.

Every number, title and bucket comes from the GitHub API. Closed items appear only under Merged.
Buckets: Merged (24h), Waiting on the Boss, Stuck (waiting on an agent, idle), No owner (open issues with no assignee),
Failing (newest run of each workflow on the default branch failed), Sweeps silent (no sweep run for 3h), In progress, Dependabot.
The section leads with what blocks: the script computes the blocking graph from explicit links only
(blocked-by relations in issue bodies, open PRs that close an issue), never from prose.
A one or two sentence summary is asked from a free OpenRouter model (PROSE_MODELS, ids ending in :free only, 25s per model, no tools);
the model ranks within that graph and names the single unblocking action, and may only name issue or PR
numbers the script computed. The summary is dropped if it names any other number.
The section posts without it when every model fails or any open PR is held or unverified.
The section carries <!-- factory-digest:REPO --> and is upserted in place on the digest issue.

Environment: GH_TOKEN, REPO (owner/name), DIGEST_ISSUE_NUMBER, DIGEST_ISSUE_REPO (default hothsys/.github),
BOSS_LOGIN (hgosalia), optional IDLE_HOURS (24), CHIEF_OPENROUTER_KEY and PROSE_MODELS (comma separated), CHIEF_OPENROUTER_BASE (OpenRouter API base). Flags: --dry-run (print, do not post), --data-only (write the
section to DATA_FILE, default /tmp/digest-data.md, and do not post).
"""

import datetime as dt
import html
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from chief import model_health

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


def last_action_item_is_boss(bodies, boss):
    """True when the latest non-empty Action Items block names the Boss (or his login) as the owner of an open item.
    bodies run oldest to newest. Empty blocks, comments with no block and admiral nudges are skipped, so they do not
    clear an open Boss item. Same rule as chief-board.py."""
    for body in reversed(bodies):
        if not body or NUDGE_MARK in body:
            continue
        block = action_block(body)
        if not block:
            continue
        return any(
            ("the boss" in ln.lower() or "@" + boss.lower() in ln.lower())
            and "[x]" not in ln.lower()
            for ln in block.splitlines()
        )
    return False


BLOCKED_BY_RE = re.compile(r"(?i)\bblocked[\s-]*by\s+#(\d+)|\bdepends?\s+on\s+#(\d+)")
CLOSES_RE = re.compile(r"(?i)\b(?:closes?|fixes?|resolves?)\s+#(\d+)")
REF_RE = re.compile(r"#(\d+)")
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


def blocking_graph(repo, open_issues, open_prs):
    """Explicit blocking links only, from the issue graph.

    Returns (blocked, linked). blocked is a list of dicts {issue, blocker,
    kind, blocker_assignees}; linked is a list of (issue, other) pairs for
    plain cross-references with no blocking claim. Kinds: blocked-by (the issue
    body says so), closes (an open PR closes the issue, so the issue waits on
    the PR). An epic is not listed as blocked by its own sub-issues: that is
    structure, not a blocker, and it filled the digest with noise. The
    model ranks within this graph; it never invents dependencies from prose.
    """
    by_number = {i["number"]: i for i in open_issues}
    blocked, linked = [], []
    blocked_seen, linked_seen = set(), set()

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
        text = body + "\n" + "\n".join(c.get("body") or "" for c in i.get("_comments", []))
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
        for m in REF_RE.finditer(text):
            target = int(m.group(1))
            if target in by_number and target != n and (n, target) not in linked_seen:
                linked_seen.add((n, target))
                linked.append((n, target))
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
    return blocked, linked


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
    suppress_prose = False
    for p in open_prs:
        n = p["number"]
        try:
            reviews = api(f"repos/{repo}/pulls/{n}/reviews?per_page=100")
        except (subprocess.CalledProcessError, OSError, ValueError):
            reviews = None
        hold = pr_hold(p, reviews)
        suppress_prose |= bool(hold)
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
        open_issues.append(dict(i, _comments=comments))
        needs_human = any(
            label.get("name") == "needs-human" for label in i.get("labels", [])
        )  # the board shows these Blocked
        boss_turn = needs_human or last_action_item_is_boss(
            [i.get("body")] + [c.get("body") for c in comments], boss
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
    blocked, linked = blocking_graph(repo, open_issues, open_prs)
    return (
        merged,
        waiting,
        stuck,
        active,
        dep_merged,
        dep_wait,
        blocked,
        linked,
        no_owner,
        failing_checks(repo),
        silent_sweep(repo),
        suppress_prose,
    )


def section(repo, data, prose, boss, prose_model=None):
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
        _linked,
        no_owner,
        failing,
        silent,
        _suppress_prose,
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
    if prose:
        lines += ["", md_link(prose)]
        if isinstance(prose_model, str) and re.fullmatch(r"[A-Za-z0-9._:/-]+", prose_model):
            lines += ["", f"<sub>Generated by `{prose_model}`</sub>"]
    return "\n".join(lines)


PROSE_PASS_SECONDS = 120
PROSE_CALL_SECONDS = 45
# All passes of one run share this, so more repos cannot outrun the job's 45 minutes.
PROSE_RUN_SECONDS = 30 * 60
RUN_DEADLINE = None  # set by the one-job run
# Reasoning counts against max_tokens, so leave room well beyond the two sentences.
PROSE_MAX_TOKENS = 4000
PROSE_RETRY_DELAY_SECONDS = 120
# Every request counts against the free daily quota, so both are capped.
PROSE_PASS_CALLS = 4
PROSE_RUN_CALLS = 40
RUN_CALLS = 0


# Failures the shared memory already knew, then what this run has seen.
KNOWN_FAILURES = {}
RUN_RESULTS = []


def record(raw, ok):
    RUN_RESULTS.append(model_health.result(raw, ok))


def count_call():
    """One request, for the weekly measurement (see chief-calls.sh). Best effort."""
    try:
        with open(os.environ.get("CHIEF_CALLS_FILE", "/tmp/chief-calls"), "a") as fh:
            fh.write("1\n")
    except OSError:
        pass


def free_models():
    return [
        (raw, raw.removeprefix("openrouter/"))
        for item in os.environ.get("PROSE_MODELS", "").split(",")
        if (raw := item.strip()).endswith(":free")
    ]


def compact_section(text):
    """Remove markup and keep whole lines within half the original section size."""
    remaining = min(2400, len(text) // 2)
    lines = []
    for line in text.splitlines():
        line = html.unescape(re.sub(r"<[^>]+>", "", line)).strip()
        if line and len(line) + 1 <= remaining:
            lines.append(line)
            remaining -= len(line) + 1
    return "\n".join(lines) or "(section omitted; use the graph only)"


class ProseRetry:
    """State shared by the two passes for this section."""

    def __init__(self):
        self.smaller_used = False
        self.unavailable = set()  # models that returned 404


OPENROUTER_BASE = "https://openrouter.ai/api/v1"


class NoProseRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Do not forward the Authorization header or the digest to a redirect.
        return None


prose_opener = urllib.request.build_opener(NoProseRedirect())


def request_prose(key, raw, model, ask, deadline, retry=None):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    base = (os.environ.get("CHIEF_OPENROUTER_BASE", "").strip() or OPENROUTER_BASE).rstrip("/")
    if base != OPENROUTER_BASE:
        print("prose: CHIEF_OPENROUTER_BASE is not the OpenRouter HTTPS API base", file=sys.stderr)
        return None
    req = urllib.request.Request(
        base + "/chat/completions",
        data=json.dumps(
            {
                "model": model,
                "max_tokens": PROSE_MAX_TOKENS,
                "reasoning": {"effort": "low"},
                "messages": [{"role": "user", "content": ask}],
            }
        ).encode(),
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
    )
    count_call()
    try:
        with prose_opener.open(req, timeout=min(PROSE_CALL_SECONDS, remaining)) as r:
            response = json.load(r)
            choice = response["choices"][0]
            content = choice["message"].get("content")
            out = " ".join(content.split()) if isinstance(content, str) else ""
            usage = response.get("usage") or {}
            details = usage.get("completion_tokens_details") or {}
            print(
                f"prose: {model} finish={choice.get('finish_reason')} "
                f"completion_tokens={usage.get('completion_tokens')} "
                f"reasoning_tokens={details.get('reasoning_tokens')}",
                file=sys.stderr,
            )
            return out, choice.get("finish_reason"), response.get("model")
    except urllib.error.HTTPError as e:
        print(f"prose: {model} HTTP {e.code}; trying the next model", file=sys.stderr)
        if e.code == 404 and retry is not None:
            retry.unavailable.add(model)
        record(raw, False)
        if e.code in (400, 404):
            # Gone or unusable for this request: not asked again this run. The shared
            # memory drops the extra key.
            RUN_RESULTS[-1]["dead"] = True
    except TimeoutError:
        print(f"prose: {model} timed out; cooling it and trying the next model", file=sys.stderr)
        record(raw, False)
    except Exception as e:
        print(
            f"prose: {model} failed ({type(e).__name__}: {e}); trying the next model",
            file=sys.stderr,
        )
        record(raw, False)
    return None


def prose(text, blocked, linked, retry=None, first=None):
    """One ordered, time-bounded pass; returns the first accepted prose and its served model ID.

    `first` moves one still-eligible model to the front, then models that already
    answered in this run. A model that returned 400 or 404 is not called again, one
    that failed twice is left out while others remain, and calls are capped per
    pass and per run.
    """
    global RUN_CALLS
    key = os.environ.get("CHIEF_OPENROUTER_KEY")
    if not key:
        return "", None
    deadline = time.monotonic() + PROSE_PASS_SECONDS
    if RUN_DEADLINE is not None:
        deadline = min(deadline, RUN_DEADLINE)
    graph = []
    for b in blocked:
        who = f" (assignee {b['blocker_assignees'][0]})" if b["blocker_assignees"] else ""
        graph.append(f"#{b['issue']} is blocked by {b['blocker']} [{b['kind']}]" + who)
    for n, target in linked:
        graph.append(f"#{n} links to #{target} (no blocking claim)")
    prefix = (
        "Summarize this repository digest section for the Boss in one or two plain sentences. "
        "Use only facts in it. Rank the blockers below and name the single unblocking action, "
        "with its issue or PR number and the assignee who can do it, so the nudge goes only to "
        "the assignee on the blocking path. No markdown.\n\n"
        "Blocking graph (script-computed, use only these links):\n"
        + ("\n".join(graph) if graph else "no explicit blockers linked")
        + "\n\n"
    )
    models = free_models()
    bad = model_health.skipped(KNOWN_FAILURES, RUN_RESULTS)
    dead = {r["model"] for r in RUN_RESULTS if r.get("dead")}
    proven = {r["model"] for r in RUN_RESULTS if r["ok"]}
    usable = [m for m in models if m[1] not in dead]
    # If everything is marked as failing, still try: a summary beats a clean record.
    usable = [m for m in usable if m[1] not in bad] or usable
    calls = 0
    for raw, model in sorted(usable, key=lambda m: (m[1] != first, m[1] not in proven)):
        if retry is not None and model in retry.unavailable:
            continue
        if calls >= PROSE_PASS_CALLS or RUN_CALLS >= PROSE_RUN_CALLS:
            print("prose: call limit reached", file=sys.stderr)
            break
        if time.monotonic() >= deadline:
            print("prose: pass time budget exhausted", file=sys.stderr)
            break
        ask = prefix + text
        while calls < PROSE_PASS_CALLS and RUN_CALLS < PROSE_RUN_CALLS:
            calls += 1
            RUN_CALLS += 1
            answer = request_prose(key, raw, model, ask, deadline, retry)
            if answer is None:
                break
            out, finish, served = answer
            bad_shape = bool(out) and (
                len(out) > 400
                or len(re.split(r"(?<=[.!?])\s+", out)) > 2
                or out.endswith(("...", "…"))
                or not re.search(r"[.!?][\"')\]]*$", out)
            )
            incomplete = finish == "length" or (bool(out) and finish is None)
            if incomplete or (finish == "stop" and bad_shape):
                # A finished answer of the wrong shape says nothing about model health.
                problem = (
                    "a cut-off answer" if incomplete else "a complete answer of the wrong shape"
                )
                compact = compact_section(text)
                if retry is not None and not retry.smaller_used and len(compact) < len(text):
                    retry.smaller_used = True
                    ask = prefix + compact
                    print(
                        f"prose: {model} returned {problem}; retrying once with less input",
                        file=sys.stderr,
                    )
                    continue
                print(
                    f"prose: {model} returned {problem}; trying the next model",
                    file=sys.stderr,
                )
                if incomplete:
                    record(raw, False)
                break
            if finish != "stop" or not out:
                print(
                    f"prose: {model} returned no complete text; trying the next model",
                    file=sys.stderr,
                )
                record(raw, False)
                break
            # Apply the same fact check to each answer, using the facts included in its own prompt.
            if not set(re.findall(r"#(\d+)", out)) <= set(re.findall(r"#(\d+)", ask)):
                print(
                    f"prose: {model} answer dropped (names an issue or PR number outside the prompt)",
                    file=sys.stderr,
                )
                break
            record(raw, True)
            return out, served
    return "", None


def proven_model(own_comment_id, unavailable):
    """An eligible model that already wrote prose in another section of today's digest.

    Each repo runs as its own job, so the shared signal is the "Generated by"
    footer on the Admiral's section comments in this digest issue. Returns None
    when there is none or it cannot be read; the usual order then applies.
    """
    issue_repo = os.environ.get("DIGEST_ISSUE_REPO", "hothsys/.github")
    num = os.environ["DIGEST_ISSUE_NUMBER"]
    try:
        comments = api(f"repos/{issue_repo}/issues/{num}/comments?per_page=100")
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        print(f"prose: could not read digest comments ({type(e).__name__})", file=sys.stderr)
        return None
    eligible = {model for _, model in free_models()} - unavailable
    for c in sorted(comments, key=lambda c: c.get("updated_at") or "", reverse=True):
        body = c.get("body") or ""
        if (
            c.get("id") == own_comment_id
            or (c.get("user") or {}).get("login") != "admiral-worlock[bot]"
            or not body.startswith("<!-- factory-digest:")
        ):
            continue
        # Only the footer we write ourselves, at the very end of the section.
        footer = re.search(r"\n<sub>Generated by `([^`\n]+)`</sub>\s*\Z", body)
        if footer and footer.group(1) in eligible:
            return footer.group(1)
    return None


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


def post_section(repo, boss, quiet=False):
    """Post one repo's section, then add its summary if a model gives one.

    Returns None when nothing is left to do, or the state retry_summary needs.
    """
    name = repo.split("/")[-1]
    if quiet:
        upsert_and_report(f"<!-- factory-digest:{name} -->\n**{name}**\n\nNo activity")
        return None
    data = compute(repo, boss, float(os.environ.get("IDLE_HOURS", "24")))
    body = section(repo, data, "", boss)
    comment_id = upsert_and_report(body)[0] if not dry_run() else None
    if dry_run() == "--data-only":
        with open(os.environ.get("DATA_FILE", "/tmp/digest-data.md"), "w") as fh:
            fh.write(body + "\n")
        return None
    # A PR visible anywhere in the section can be recommended by the model.
    # Keep the computed section and skip prose rather than trust a wording filter.
    if data[-1]:
        if dry_run():
            print(body)
        return None
    retry = ProseRetry()
    written, model = prose(body, data[6], data[7], retry)
    if dry_run():
        print(section(repo, data, written, boss, model))
        return None
    if written:
        replace_section(comment_id, body, section(repo, data, written, boss, model))
        return None
    if not (os.environ.get("CHIEF_OPENROUTER_KEY") and free_models()):
        return None
    return {
        "repo": repo,
        "boss": boss,
        "data": data,
        "body": body,
        "id": comment_id,
        "retry": retry,
    }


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


def replace_section(comment_id, old, new):
    """Edit our own comment, only if nobody changed it since we wrote it."""
    issue_repo = os.environ.get("DIGEST_ISSUE_REPO", "hothsys/.github")
    path = f"repos/{issue_repo}/issues/comments/{comment_id}"
    current = api(path, paginate=False)
    if (
        len(current) != 1
        or current[0].get("body") != old
        or (current[0].get("user") or {}).get("login") != "admiral-worlock[bot]"
    ):
        print(f"prose: comment {comment_id} changed; skipping the summary update", file=sys.stderr)
        return False
    api(path, "PATCH", {"body": new})
    return True


def retry_summary(pending):
    """Second and last try for a section that has no summary yet."""
    retry = pending["retry"]
    first = proven_model(pending["id"], retry.unavailable)
    data, repo, boss = pending["data"], pending["repo"], pending["boss"]
    written, model = prose(pending["body"], data[6], data[7], retry, first)
    if not written:
        return
    new = section(repo, data, written, boss, model)
    if replace_section(pending["id"], pending["body"], new):
        print(f"updated comment {pending['id']} with recovered prose")


def main():
    global RUN_CALLS
    RUN_CALLS = 0
    repo, boss = os.environ["REPO"], os.environ.get("BOSS_LOGIN", "hgosalia")
    pending = post_section(repo, boss, "--quiet" in sys.argv)
    if pending:
        time.sleep(PROSE_RETRY_DELAY_SECONDS)
        retry_summary(pending)


def run():
    """chief.py subcommand entry: identical to running chief-digest.py."""
    main()


if __name__ == "__main__":
    run()
