"""One recovery of a verified default assignment; never assigns or edits a card."""

import argparse
import json
import os
import re
import subprocess
from pathlib import Path

from chief import board, nudge
from chief.rerun import BOT, REPO, GitHub

OWNER = "mindfazer"  # The existing fallback never assigns another agent.
HOLDS = {"digest", "needs-human", "no-chief", "hold", "on-hold", "do-not-merge"}
NUM = r"[1-9][0-9]{0,18}"
MARK = re.compile(
    rf"<!-- chief-triage-recovery issue=({NUM}) assignment=({NUM}) origin=({NUM}) "
    rf"claim=(0|{NUM}) state=(pending|claimed|ready|question) -->"
)
READY_LINE = "Triage completed for @mindfazer. The existing assignment is unchanged."
DEFAULT_QUESTION = "Can you confirm the acceptance criteria are ready to build, or name the requirement that is missing?"


def bot(row):
    user = row.get("user") or {}
    return user.get("login") == BOT and user.get("type") == "Bot"


def record(row):
    first = (row.get("body") or "").split("\n", 1)[0]
    match = MARK.fullmatch(first)
    if not match or not bot(row):
        return None
    number, assignment, origin, claim, state = match.groups()
    if (state == "pending") != (claim == "0"):
        return None
    return (int(number), int(assignment), int(origin), int(claim), state)


def body(number, assignment, origin, claim, state, text):
    return (
        f"<!-- chief-triage-recovery issue={number} assignment={assignment} "
        f"origin={origin} claim={claim} state={state} -->\n{text}"
    )


def ready_notice(text, number, assignees):
    if OWNER not in assignees or not isinstance(text, str):
        return False
    marker, _, content = text.rstrip("\r\n").partition("\n")
    match = MARK.fullmatch(marker.rstrip("\r"))
    return bool(
        match
        and match[1] == str(number)
        and match[4] != "0"
        and match[3] != match[4]
        and match[5] == "ready"
        and content == READY_LINE
    )


def gh_args(*args):
    proc = subprocess.run(["gh", "api", *args], capture_output=True, text=True, timeout=25)
    if proc.returncode:
        raise RuntimeError("GitHub could not confirm triage recovery state")
    return json.loads(proc.stdout)


class Recovery(GitHub):
    def replace(self, comment_id, value):
        self.require_public()
        return gh_args(
            f"{self.root}/issues/comments/{comment_id}", "-X", "PATCH", "-f", f"body={value}"
        )


def issue_ok(issue, repo, number):
    return (
        type(number) is int
        and number > 0
        and issue.get("number") == number
        and issue.get("url") == f"https://api.github.com/repos/{repo}/issues/{number}"
        and issue.get("state") == "open"
        and not issue.get("locked")
        and "pull_request" not in issue
        and [a.get("login") for a in issue["assignees"]] == [OWNER]
        and not HOLDS.intersection(label["name"].casefold() for label in issue["labels"])
    )


def last_assignment(api, number):
    trail = api.rows(f"issues/{number}/timeline")
    lane_writes = [e for e in trail if e.get("event") == "project_v2_item_status_changed"]
    if lane_writes and (lane_writes[-1].get("actor") or {}).get("type") == "User":
        return None  # Preserve a human-set lane rather than assuming it is queue drift.
    changes = [e for e in trail if e.get("event") in {"assigned", "unassigned"}]
    if not changes:
        return None
    last = changes[-1]
    if (
        last["event"] != "assigned"
        or (last.get("actor") or {}).get("login") != BOT
        or (last.get("assignee") or {}).get("login") != OWNER
        or type(last.get("id")) is not int
        or last["id"] <= 0
    ):
        return None
    return last["id"]


def issue_author(issue):
    user = issue.get("user") or {}
    login = user.get("login") or ""
    if (
        user.get("type") != "User"
        or not re.fullmatch(r"[A-Za-z0-9-]{1,39}", login)
        or login.casefold() in {OWNER, board.BOSS.casefold()}
        or issue.get("author_association") not in {"OWNER", "MEMBER", "COLLABORATOR"}
    ):
        return None
    return login


def graph_view(issue, rows):
    return {
        "number": issue["number"],
        "author": issue["user"],
        "assignees": {"nodes": issue["assignees"], "totalCount": len(issue["assignees"])},
        "comments": {
            "nodes": [
                {
                    "body": c.get("body"),
                    "author": {
                        **(c.get("user") or {}),
                        "__typename": (c.get("user") or {}).get("type"),
                    },
                }
                for c in rows
            ]
        },
    }


def work_started(api, number):
    for branch in api.rows("branches"):
        match = nudge.BRANCH.match(branch.get("name") or "")
        if match and int(match[1]) == number:
            return True
    linked = re.compile(rf"\b(?:closes|fixes|resolves)\s+#{number}\b", re.I)
    # REST issues includes PRs and their bodies; no extra token scope is needed.
    return any(
        "pull_request" in pr and linked.search(pr.get("body") or "")
        for pr in api.rows("issues?state=open")
    )


def open_action_items(bodies):
    """A blank heading or routine nudge cannot clear a prior request."""
    for text in reversed(bodies):
        if not text or board.NUDGE_MARK in text:
            continue
        block = board.action_block(text)
        if not block:
            continue
        for line in block.splitlines():
            item = re.sub(r"^\s*(?:[-*+]\s+|[0-9]+[.)]\s+)", "", line).strip()
            if (
                item
                and not re.fullmatch(r"none[.!]?", item, re.I)
                and not re.match(r"^\[x\](?:\s|$)", item, re.I)
            ):
                return True
        return False
    return False


def matching_receipt(rows, number, assignment):
    """Concurrent fallback comments describe one assignment, not two chances."""
    if assignment is None:
        return None
    matches = [(c, r) for c in rows if (r := record(c)) and r[0] == number]
    if not matches or any(
        r[1] != assignment or type(c.get("id")) is not int or c["id"] <= 0 for c, r in matches
    ):
        return None
    if len({c["id"] for c, _ in matches}) != len(matches):
        return None
    spent = [(c, r) for c, r in matches if r[-1] != "pending"]
    if spent:
        return spent[0] if len(spent) == 1 else None
    return min(matches, key=lambda match: match[0]["id"])


def eligible(issue, rows, repo, number, backlog):
    """Treat stale status, competing evidence and existing asks as no authority."""
    if (
        not issue_ok(issue, repo, number)
        or issue.get("node_id") not in backlog
        or not issue_author(issue)
    ):
        return False
    view = graph_view(issue, rows)
    comments = view["comments"]["nodes"]
    contents = [issue.get("body"), *(c.get("body") for c in comments)]
    if board.has_spec_signal(view) or board.lane_override(comments) or open_action_items(contents):
        return False
    # Conservatively leave explicit dependency threads alone, even if a dependency
    # just closed and the normal board pass has not yet reconciled it.
    return not any(board.blocker_refs(s) for s in contents)


def fall_back(api, number, run):
    api.require_public()
    i = api.get(f"issues/{number}")
    if not issue_ok(i, api.repo, number) or not issue_author(i):
        return
    assignment = last_assignment(api, number)
    if assignment is None:
        return
    rows = api.rows(f"issues/{number}/comments")
    if any(r and r[:2] == (number, assignment) for c in rows if (r := record(c))):
        return
    value = body(
        number,
        assignment,
        run,
        0,
        "pending",
        "The default assignment is in place, but triage is incomplete.",
    )
    result = api.comment(number, value)
    if not bot(result) or result.get("body") != value:
        raise ValueError("fallback receipt unconfirmed")


def claim_one(api, run, backlog, refresh=None):
    if not backlog:
        return None
    for i in api.rows("issues?state=open"):
        n = i.get("number")
        if not issue_ok(i, api.repo, n) or i.get("node_id") not in backlog:
            continue
        rows = api.rows(f"issues/{n}/comments")
        if not any(record(c) for c in rows):
            continue
        hit = matching_receipt(rows, n, last_assignment(api, n))
        if hit is None:
            continue
        receipt, (_, assignment, origin, claimed_run, status) = hit
        if status not in {"pending", "claimed"} or origin == run:
            continue
        live = api.get(f"issues/{n}")
        current_backlog = refresh() if refresh else backlog
        if not eligible(live, rows, api.repo, n, current_backlog) or work_started(api, n):
            continue
        if status == "claimed":
            # A completed sweep may have lost its model reply or stopped before
            # publishing. Close that claim with one scope question, never rerun it.
            prior = api.get(f"actions/runs/{claimed_run}")
            if (
                prior.get("id") == claimed_run
                and prior.get("status") == "completed"
                and prior.get("event") == "workflow_dispatch"
                and (prior.get("actor") or {}).get("login") == BOT
                and (prior.get("head_repository") or {}).get("full_name") == api.repo
            ):
                finish(api, n, receipt["id"], claimed_run, current_backlog, "")
                return None
            continue
        value = body(
            n,
            assignment,
            origin,
            run,
            "claimed",
            "Admiral claimed the one triage recovery attempt.",
        )
        new = api.replace(receipt["id"], value)
        if new.get("id") != receipt["id"] or not bot(new) or new.get("body") != value:
            raise ValueError("recovery claim unconfirmed; no retry")
        return n, receipt["id"]
    return None


def verified_claim(api, number, comment_id, run, backlog):
    live = api.get(f"issues/{number}")
    rows = api.rows(f"issues/{number}/comments")
    hit = matching_receipt(rows, number, last_assignment(api, number))
    if hit is None:
        return None
    receipt, (_, assignment, origin, claim, state) = hit
    if (
        receipt.get("id") != comment_id
        or claim != run
        or state != "claimed"
        or not eligible(live, rows, api.repo, number, backlog)
        or work_started(api, number)
    ):
        return None
    return live, assignment, origin


def reply_state(text, issue):
    fields = text.strip().splitlines()
    if len(fields) == 2 and fields[0] == f"READY: {OWNER}" and fields[1].startswith("EVIDENCE: "):
        evidence = fields[1].removeprefix("EVIDENCE: ")
        sections = re.split(r"(?m)^#{1,6}\s+", issue.get("body") or "")
        spec_sections = [
            section.partition("\n")[2]
            for section in sections[1:]
            if re.search(r"(?i)expected behavior|acceptance criteria", section.partition("\n")[0])
        ]
        if 12 <= len(evidence) <= 200 and any(evidence in section for section in spec_sections):
            return "ready", READY_LINE
    # Post a deterministic, named question, not unrestricted model output. This
    # remains a scope question, not a request to post a Ready token.
    recipient = issue_author(issue)
    return "question", (
        "Triage could not confirm the work is ready. The existing assignment is unchanged.\n\n"
        f"## Action Items\n- [ ] @{recipient}: {DEFAULT_QUESTION}"
    )


def file_text(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 4_000:
        return ""
    return path.read_text(encoding="utf-8", errors="replace")


def finish(api, number, comment, run, backlog, reply):
    hit = verified_claim(api, number, comment, run, backlog)
    if hit is None:
        return
    live, assignment, origin = hit
    state, message = reply_state(reply, live)
    value = body(number, assignment, origin, run, state, message)
    result = api.replace(comment, value)
    if result.get("id") != comment or not bot(result) or result.get("body") != value:
        raise ValueError("recovery outcome unconfirmed; no second attempt")


def run():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("record", "claim", "verify", "finish"))
    parser.add_argument("ids", nargs="*", type=int)
    parser.add_argument("--reply", type=Path)
    args = parser.parse_args()
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    identity = os.environ.get("GITHUB_REPOSITORY_ID", "")
    rid = os.environ.get("GITHUB_RUN_ID", "")
    if (
        not REPO.fullmatch(repo)
        or repo.casefold() in nudge.EXCLUDED_REPOS
        or os.environ.get("GITHUB_RUN_ATTEMPT") != "1"
        or not re.fullmatch(NUM, identity)
        or not re.fullmatch(NUM, rid)
    ):
        return 1 if args.mode == "verify" else 0
    api = Recovery(repo, int(identity))
    rid = int(rid)
    try:
        if args.mode == "record":
            (number,) = args.ids
            fall_back(api, number, rid)
            return 0
        api.require_public()

        def read_backlog():
            return nudge.ready_for_repo(repo, lane="Backlog")

        backlog = read_backlog()
        if args.mode == "claim":
            hit = claim_one(api, rid, backlog, refresh=read_backlog)
            if hit:
                print(*hit)
        elif args.mode == "verify":
            if not verified_claim(api, *args.ids, rid, backlog):
                return 1
        else:
            finish(api, *args.ids, rid, backlog, file_text(args.reply) if args.reply else "")
    except (OSError, TypeError, KeyError, ValueError, RuntimeError, subprocess.SubprocessError):
        print(
            "::warning::Triage recovery state could not be verified; stopped without repeating it.",
            file=os.sys.stderr,
        )
        return 1
    return 0
