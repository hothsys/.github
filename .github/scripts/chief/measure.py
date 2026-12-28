#!/usr/bin/env python3
"""Admiral Worlock weekly measurement (#403). NO AI. Posts one marked section on the
pinned Factory Digest issue, so the charter is itself measured:

- median wait per owner: issue open -> first assigned comment or branch, for issues
  closed in the last 7 days, grouped by assignee
- stalls: open assigned issues with no activity in 24h+, by board lane
- review turnaround: PR open -> first review, and open -> merge, 7-day window
- owner-queue depth: cards in Blocked now
- lane flips per card in 24h: from the board state file (cache-restored by the caller)
- Admiral model calls per day: requests recorded by the triage, sweep, respond, digest
  and PR summary jobs over 7 days, against the OpenRouter 1000/day ceiling

Environment: GH_TOKEN (App token, org read), ORG (hothsys), DIGEST_ISSUE_NUMBER,
DIGEST_ISSUE_REPO (default hothsys/.github), BOSS_LOGIN (hgosalia),
CHIEF_BOARD_STATE (default /tmp/chief-board-state.json), SKIP_REPOS. Flag: --dry-run
"""

import datetime as dt
import json
import os
import re
import statistics
import subprocess
import sys

NOW = dt.datetime.now(dt.timezone.utc)  # noqa: UP017 (dt.UTC needs Python 3.11+; stay py310-compatible)
ORG = os.environ.get("ORG", "hothsys")
BOSS = os.environ.get("BOSS_LOGIN", "hgosalia")
STATE = os.environ.get("CHIEF_BOARD_STATE", "/tmp/chief-board-state.json")
MARK = "factory-measurement"
# Each job that calls a model uploads an artifact named for its request count.
CALLS_ARTIFACT = re.compile(r"chief-model-calls-(\d+)-[a-z]+-\d+")


def api(path, paginate=False):
    cmd = ["gh", "api", path] + (["--paginate"] if paginate else [])
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[:300])
    if not paginate:
        return json.loads(r.stdout) if r.stdout.strip() else {}
    items, dec, i = [], json.JSONDecoder(), 0
    s = r.stdout.strip()
    while i < len(s):
        v, j = dec.raw_decode(s, i)
        items += v if isinstance(v, list) else [v]
        i = j
        while i < len(s) and s[i].isspace():
            i += 1
    return items


def ts(s):
    return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)  # noqa: UP017 (dt.UTC needs Python 3.11+; stay py310-compatible)


def recorded_calls(repo, since):
    """(created, count) for each call record in the repo since `since`, newest first."""
    found, page = [], 1
    while True:
        payload = api(f"repos/{repo}/actions/artifacts?per_page=100&page={page}")
        if not isinstance(payload, dict):
            raise RuntimeError("unexpected artifact page")
        batch = payload.get("artifacts", [])
        for artifact in batch:
            match = CALLS_ARTIFACT.fullmatch(artifact.get("name") or "")
            if match and ts(artifact["created_at"]) >= since:
                found.append((ts(artifact["created_at"]), int(match.group(1))))
        # Newest first, so a page ending before the window is the last one needed.
        if len(batch) < 100 or ts(batch[-1]["created_at"]) < since:
            return found
        page += 1


def model_calls_line(repos):
    records, unread = [], 0
    for repo in repos:
        try:
            records += recorded_calls(f"{ORG}/{repo}", NOW - dt.timedelta(days=7))
        except RuntimeError:
            unread += 1
    missed = f", at least: {unread} repo{'s' if unread != 1 else ''} unread" if unread else ""
    if not records:
        return f"- Admiral model calls: none recorded{missed} (ceiling 1000/day)"
    days = (NOW - min(created for created, _ in records)).total_seconds() / 86400
    days = min(7.0, max(1.0, days))
    window = "this week" if days >= 6 else f"over the {days:.0f} day(s) recorded so far"
    per_day = sum(n for _, n in records) / (7 if days >= 6 else days)
    return f"- Admiral model calls: about {per_day:.0f}/day {window}{missed} (ceiling 1000/day)"


def median(xs):
    return f"{statistics.median(xs):.1f}h" if xs else "n/a"


BOARD_QUERY = """query($org:String!,$after:String){organization(login:$org){projectV2(number:2){
  items(first:100,after:$after){totalCount pageInfo{hasNextPage endCursor} nodes{
    status:fieldValueByName(name:"Status"){... on ProjectV2ItemFieldSingleSelectValue{name}}
    content{... on Issue{id repository{visibility}} ... on PullRequest{id repository{visibility}}}}}}}}"""
BOARD_PAGE_SIZE = 100
BOARD_MAX_PAGES = 100


def board_cards():
    """Public board cards as content id -> lane, following every page cursor.

    Returns None when any page cannot be read completely, so the caller
    reports depth and lane flips as unavailable instead of counting a
    partial board as complete. Paging metadata must be explicit and
    consistent: a boolean hasNextPage, a fresh non-empty cursor while
    more pages remain, and a totalCount the rows read add up to. The
    read is bounded, and a malformed row fails the whole read instead
    of raising or being silently skipped.
    """
    cards, after, seen_cursors, total, rows = {}, None, set(), None, 0
    for _ in range(BOARD_MAX_PAGES):
        cmd = ["gh", "api", "graphql", "-f", f"query={BOARD_QUERY}", "-f", f"org={ORG}"]
        if after:
            cmd += ["-f", f"after={after}"]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True)
        except OSError:
            return None
        if r.returncode != 0:
            return None
        try:
            payload = json.loads(r.stdout)
            items = payload["data"]["organization"]["projectV2"]["items"]
            nodes, page, count = items["nodes"], items["pageInfo"], items["totalCount"]
        except (ValueError, KeyError, TypeError):
            return None
        if not isinstance(payload, dict) or payload.get("errors"):
            return None
        if not isinstance(nodes, list) or len(nodes) > BOARD_PAGE_SIZE:
            return None
        if not isinstance(page, dict) or type(page.get("hasNextPage")) is not bool:
            return None
        if type(count) is not int or count < 0 or (total is not None and count != total):
            return None
        total = count
        if total > BOARD_MAX_PAGES * BOARD_PAGE_SIZE:
            return None
        rows += len(nodes)
        if rows > total:
            return None
        for item in nodes:
            if not isinstance(item, dict):
                return None
            status, content = item.get("status"), item.get("content")
            if status is not None and not isinstance(status, dict):
                return None
            lane = status.get("name") if status else None
            if lane is not None and not isinstance(lane, str):
                return None
            if content is None:
                continue
            if not isinstance(content, dict):
                return None
            repo = content.get("repository")
            if repo is not None and not isinstance(repo, dict):
                return None
            visibility = repo.get("visibility") if repo else None
            if visibility is not None and not isinstance(visibility, str):
                return None
            if visibility != "PUBLIC":
                continue
            cid = content.get("id")
            if not isinstance(cid, str) or not cid:
                return None
            if cid in cards and cards[cid] != lane:
                return None
            cards[cid] = lane
        cursor = page.get("endCursor")
        if cursor is not None and (not isinstance(cursor, str) or not cursor):
            return None
        if not page["hasNextPage"]:
            return cards if rows == total else None
        if not nodes or rows >= total or not cursor or cursor in seen_cursors:
            return None
        seen_cursors.add(cursor)
        after = cursor
    return None


def main(dry):
    week_start = NOW - dt.timedelta(days=7)
    week_ago = week_start.isoformat(timespec="seconds").replace("+00:00", "Z")
    day_ago = NOW - dt.timedelta(hours=24)
    repos = [
        r["name"]
        for r in api(f"orgs/{ORG}/repos?type=public&per_page=100", paginate=True)
        if r.get("visibility") == "public" and not r["archived"]
    ]
    skip = set(os.environ.get("SKIP_REPOS", "demo-repository,starter-template").split(","))
    repos = [r for r in repos if r not in skip]

    wait = {}  # owner -> [hours open->first assignee comment]
    stalls = {}  # lane -> count
    open_to_review, open_to_merge = [], []
    for repo in repos:
        since = week_ago
        for i in api(
            f"repos/{ORG}/{repo}/issues?state=all&since={since}&per_page=100", paginate=True
        ):
            if "pull_request" in i:
                continue
            if any(lbl["name"] == "digest" for lbl in i["labels"]):
                continue
            who = i["assignee"]["login"] if i.get("assignee") else None
            if i["state"] == "open" and who and ts(i["updated_at"]) < day_ago:
                stalls[repo] = stalls.get(repo, 0) + 1
            if i["state"] == "closed" and who and ts(i["closed_at"]) > week_start:
                wait.setdefault(who, []).append(
                    (ts(i["closed_at"]) - ts(i["created_at"])).total_seconds() / 3600
                )
        for pr in api(
            f"repos/{ORG}/{repo}/pulls?state=all&sort=updated&direction=desc&per_page=30",
            paginate=True,
        ):
            if ts(pr["updated_at"]) < week_start:
                continue
            reviews = api(f"repos/{ORG}/{repo}/pulls/{pr['number']}/reviews?per_page=100")
            first = min(
                (
                    ts(r["submitted_at"])
                    for r in reviews
                    if r["user"]["login"] not in ("github-advanced-security[bot]",)
                ),
                default=None,
            )
            if first:
                open_to_review.append((first - ts(pr["created_at"])).total_seconds() / 3600)
            if pr.get("merged_at"):
                open_to_merge.append(
                    (ts(pr["merged_at"]) - ts(pr["created_at"])).total_seconds() / 3600
                )

    # owner-queue depth: Blocked cards on the org board, every page
    public_cards = board_cards()
    depth = (
        sum(status == "Blocked" for status in public_cards.values())
        if public_cards is not None
        else None
    )

    # lane flips in 24h, from the board state file
    flips, flags = {}, []
    try:
        with open(STATE) as fh:
            state = json.load(fh)
        for cid, st in state.get("cards", {}).items():
            if public_cards is None or cid not in public_cards:
                continue
            recent = [t for t in st.get("flips", []) if NOW.timestamp() - t < 86400]
            if recent:
                flips[len(recent)] = flips.get(len(recent), 0) + 1
        flags = [f for f in state.get("flags", []) if NOW.timestamp() - f.get("at", 0) < 86400]
    except Exception:
        flags = [{"kind": "board-state-missing-at-measure"}]

    calls_line = model_calls_line(repos)

    lines = [f"<!-- {MARK} -->", "**Weekly measurement**", ""]
    lines.append(
        "- Median wait (issue open to close, by owner): "
        + (
            ", ".join(f"{w}: {median(v)} ({len(v)})" for w, v in sorted(wait.items()))
            or "no closed issues this week"
        )
    )
    lines.append(
        "- Stalls (open, assigned, idle 24h+): "
        + (", ".join(f"{k}: {v}" for k, v in sorted(stalls.items())) or "none")
    )
    lines.append(
        f"- Review turnaround: open to first review {median(open_to_review)}, open to merge {median(open_to_merge)}"
    )
    if depth is None:
        lines.append("- Owner-queue depth: unavailable (board read incomplete)")
        lines.append("- Lane flips in 24h: unavailable (board read incomplete)")
    else:
        lines.append(f"- Owner-queue depth: {depth} card{'s' if depth != 1 else ''} in Blocked")
        lines.append(
            "- Lane flips in 24h: "
            + (
                ", ".join(f"{n} cards at {c}" for n, c in sorted(flips.items(), reverse=True))
                or "none"
            )
        )
    # Historical cache flags can contain identifiers from earlier board runs.
    for kind in sorted(
        {
            f["kind"]
            for f in flags
            if f.get("kind") in {"flip-cap", "board-state-reset", "board-state-missing-at-measure"}
        }
    ):
        lines.append(f"- Board flag: {kind}")
    lines.append(calls_line)
    body = "\n".join(lines)
    if dry:
        print(body)
        return
    issue_repo = os.environ.get("DIGEST_ISSUE_REPO", f"{ORG}/.github")
    num = os.environ["DIGEST_ISSUE_NUMBER"]
    # upsert: replace the marked section on the digest issue, or add it
    comments = api(f"repos/{issue_repo}/issues/{num}/comments?per_page=100")
    mine = [
        c
        for c in comments
        if (c.get("user") or {}).get("login") == "admiral-worlock[bot]"
        and MARK in (c.get("body") or "")
    ]
    if mine:
        subprocess.run(
            [
                "gh",
                "api",
                "-X",
                "PATCH",
                f"repos/{issue_repo}/issues/comments/{mine[-1]['id']}",
                "--input",
                "-",
            ],
            input=json.dumps({"body": body}),
            capture_output=True,
            text=True,
            check=True,
        )
        print(f"measurement updated on {issue_repo}#{num}")
    else:
        subprocess.run(
            [
                "gh",
                "api",
                "-X",
                "POST",
                f"repos/{issue_repo}/issues/{num}/comments",
                "--input",
                "-",
            ],
            input=json.dumps({"body": body}),
            capture_output=True,
            text=True,
            check=True,
        )
        print(f"measurement posted on {issue_repo}#{num}")


def run():
    """chief.py subcommand entry: identical to running chief-measure.py."""
    try:
        main("--dry-run" in sys.argv)
    except (RuntimeError, KeyError, subprocess.CalledProcessError) as e:
        print(f"::error::measurement failed: {e}")
        sys.exit(1)


if __name__ == "__main__":
    run()
