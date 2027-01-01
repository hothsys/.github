#!/usr/bin/env python3
"""Admiral Worlock reaction trigger (#416). NO AI.

One tap replaces the typed trigger words:
  - Issue comments: the Boss's thumbs-up on the LATEST comment of an open issue
    means ready/proceed, exactly as typing "@admiral-worlock ready" does: the
    Admiral posts a marked "Unblocked.", which clears an open Boss item on the
    board and in the digest.
  - PR bodies: the Boss's rocket on an open PR body means merge when green: once
    CI is green, no changes are requested, and the PR is not a draft and not in
    conflict, the Admiral squash-merges against the exact head commit, like the
    gate's stage-2 bot merge.

Record-and-skip: a state file records (reaction id, user), so each reaction acts
exactly once, and remembers rocket reactions until the merge lands. Only the
Boss's own account triggers anything; every other reaction is ignored. v1 scope
is Boss-only; widening is a later, deliberate step.

Environment: GH_TOKEN, REPO (owner/name), BOSS_LOGIN (hgosalia),
APPROVERS (JSON list of trusted reviewer logins, as in the gate),
optional CHIEF_REACT_STATE, MAX_ACTIONS (5). Flag: --dry-run
"""

import datetime
import json
import os
import re
import subprocess
import sys
import time

REPO = os.environ["REPO"]
BOSS = os.environ.get("BOSS_LOGIN", "hgosalia")
DRY = "--dry-run" in sys.argv
MAX_ACTIONS = int(os.environ.get("MAX_ACTIONS", "5"))
STATE = os.environ.get("CHIEF_REACT_STATE", "/tmp/chief-react-state.json")
APPROVERS = set(json.loads(os.environ.get("APPROVERS") or "[]"))
TRUSTED_ASSOC = {"OWNER", "MEMBER", "COLLABORATOR"}

READY = "+1"  # thumbs-up on the latest issue comment = ready/proceed
MERGE = "rocket"  # rocket on a PR body = merge when green


def api(path, method="GET", payload=None):
    cmd = ["gh", "api", "-X", method, path]
    if payload is not None:
        cmd.extend(["--input", "-"])
    r = subprocess.run(
        cmd,
        input=json.dumps(payload) if payload is not None else None,
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        raise RuntimeError(f"gh api {path}: {(r.stderr or r.stdout).strip()[:300]}")
    return json.loads(r.stdout or "{}")


def api_pages(path, key):
    """Return complete list pages or fail before treating the list as authoritative."""
    try:
        result = subprocess.run(
            ["gh", "api", "--method", "GET", "--paginate", "--slurp", path],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"complete GitHub list timed out: {path}") from exc
    if result.returncode:
        raise RuntimeError(f"gh api {path}: {(result.stderr or result.stdout).strip()[:300]}")
    try:
        pages = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"invalid response for complete GitHub list: {path}") from exc
    if not isinstance(pages, list) or not pages or not all(isinstance(p, list) for p in pages):
        raise RuntimeError(f"incomplete response for GitHub list: {path}")
    seen = set()
    for page in pages:
        for row in page:
            identity = row.get(key) if isinstance(row, dict) else None
            if type(identity) is not int or identity <= 0 or identity in seen:
                raise RuntimeError(f"invalid or repeated item in GitHub list: {path}")
            seen.add(identity)
    return pages


def api_list(path, key):
    return [item for page in api_pages(path, key) for item in page]


def latest_comment(comments):
    if not comments:
        return None
    if any(not isinstance(c.get("created_at"), str) or not c["created_at"] for c in comments):
        raise RuntimeError("GitHub comments did not contain complete creation timestamps")
    return max(comments, key=lambda c: (c["created_at"], c["id"]))


def new_reactions(reactions, content, seen):
    """Unrecorded reactions of one kind from the Boss. Only his account counts."""
    return [
        r
        for r in reactions
        if r.get("content") == content
        and (r.get("user") or {}).get("login") == BOSS
        and str(r.get("id")) not in seen
    ]


def checks_green(check_runs):
    """Every check run finished successfully. No runs at all is NOT green."""
    if not check_runs:
        return False
    for c in check_runs:
        if c.get("status") != "completed":
            return False
        if c.get("conclusion") not in ("success", "neutral", "skipped"):
            return False
    return True


def merge_decision(pr, check_runs, reviews):
    """(ready, why) for a rocket-marked PR."""
    if pr.get("draft"):
        return False, "draft"
    if pr.get("mergeable_state") == "dirty":
        return False, "merge conflicts"
    latest = {}
    for r in reviews:
        if r.get("state") in ("APPROVED", "CHANGES_REQUESTED"):
            latest[(r.get("user") or {}).get("login")] = r["state"]
    if "CHANGES_REQUESTED" in latest.values():
        return False, "changes requested"
    if not checks_green(check_runs):
        return False, "CI not green"
    return True, "green"


def load_state():
    try:
        with open(STATE) as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {"seen": {}, "pending_merges": {}}


def save_state(state):
    with open(STATE, "w") as f:
        json.dump(state, f)


ROCKET_MARK = re.compile(
    r"<!-- admiral-worlock-rocket reaction=(\d+) sha=([0-9a-f]+|none) state=(recorded|dropped) -->"
)
ROCKET_FRESH_SECONDS = 6 * 3600
ADMIRAL = "admiral-worlock[bot]"
# The marker tells the board and digest that the Boss answered (his thumbs-up). They trust it
# only from the Admiral's login, so an agent cannot forge it.
UNBLOCK_BODY = "Unblocked.\n\n<!-- admiral-worlock-unblock -->\n\n## Action Items\nNone"


def parse_ts(value):
    try:
        return datetime.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=datetime.timezone.utc  # noqa: UP017
        )
    except (TypeError, ValueError):
        return None


def rocket_record(comments, reaction_id):
    """Latest permanent rocket record for one reaction, or None. The record lives in a
    PR comment, so losing the cache state file cannot make an old rocket count again."""
    found = None
    for c in comments:
        if (c.get("user") or {}).get("login") != ADMIRAL:
            continue  # a marker anyone else wrote proves nothing
        for m in ROCKET_MARK.finditer(c.get("body") or ""):
            if int(m.group(1)) == reaction_id:
                found = {"sha": m.group(2), "state": m.group(3)}
    return found


def rocket_marker(reaction_id, sha, state):
    return f"<!-- admiral-worlock-rocket reaction={reaction_id} sha={sha} state={state} -->"


def trusted_head_approval(reviews, sha, reaction, author):
    """True only when a trusted reviewer approved this exact head no later than
    the rocket. Trusted means the gate's rule: an APPROVERS login or an
    OWNER, MEMBER, or COLLABORATOR association, never the PR author or the
    Admiral. Commit timestamps are author-controlled and a reaction alone
    does not say which head was on screen, so without that
    server-timestamped exact-head record the merge stays manual."""
    reacted = parse_ts(reaction.get("created_at"))
    if reacted is None:
        return False

    def trusted(r):
        login = (r.get("user") or {}).get("login")
        if not login or login in (author, ADMIRAL):
            return False
        return login in APPROVERS or r.get("author_association") in TRUSTED_ASSOC

    return any(
        trusted(r)
        and r.get("state") == "APPROVED"
        and r.get("commit_id") == sha
        and (submitted := parse_ts(r.get("submitted_at"))) is not None
        and submitted <= reacted
        for r in reviews
    )


def comment(number, body):
    api(f"repos/{REPO}/issues/{number}/comments", "POST", {"body": body})


def main():
    state = load_state()
    seen = state["seen"]
    pending = state["pending_merges"]
    now = int(time.time())
    actions = 0

    # Issue mapping: thumbs-up on the latest comment = ready/proceed.
    issues = api_list(f"repos/{REPO}/issues?state=open&per_page=100", "number")
    pr_pages = api_pages(f"repos/{REPO}/pulls?state=open&per_page=100", "number")
    open_nums = {pr["number"] for page in pr_pages for pr in page}
    for i in issues:
        if "pull_request" in i or actions >= MAX_ACTIONS:
            continue
        labels = {lb["name"] for lb in i.get("labels", [])}
        if "digest" in labels:
            continue
        comment_path = f"repos/{REPO}/issues/{i['number']}/comments?per_page=100"
        latest = latest_comment(api_list(comment_path, "id"))
        if latest is None:
            continue
        hits = new_reactions(
            api_list(f"repos/{REPO}/issues/comments/{latest['id']}/reactions?per_page=100", "id"),
            READY,
            seen,
        )
        if hits and latest_comment(api_list(comment_path, "id")) != latest:
            # A new comment or another change landed during discovery.
            continue
        for r in hits:
            if actions >= MAX_ACTIONS:
                break
            print(f"issue #{i['number']}: Boss thumbs-up on the latest comment -> ready")
            if not DRY:
                comment(i["number"], UNBLOCK_BODY)
                seen[str(r["id"])] = now
            actions += 1

    # PR mapping: rocket on the body = merge when green.
    # Preserve the existing discovery boundary for new merge approvals. All
    # pages only determine whether a previously bound pending PR is still open.
    for pr in pr_pages[0]:
        if actions >= MAX_ACTIONS:
            break
        rockets = new_reactions(api(f"repos/{REPO}/issues/{pr['number']}/reactions"), MERGE, {})
        if not rockets:
            continue
        comments = api_list(f"repos/{REPO}/issues/{pr['number']}/comments?per_page=100", "id")
        for r in rockets:
            record = rocket_record(comments, r["id"])
            if record is not None:
                seen[str(r["id"])] = now
                if record["state"] == "recorded" and record["sha"] != "none":
                    pending.setdefault(
                        str(pr["number"]),
                        {"reaction_id": r["id"], "at": now, "sha": record["sha"]},
                    )
                continue
            if str(r["id"]) in seen:
                continue
            reacted = parse_ts(r.get("created_at"))
            if reacted is None or now - reacted.timestamp() > ROCKET_FRESH_SECONDS:
                # No permanent record and not fresh: do nothing instead of guessing
                # which commit this old rocket approved.
                print(f"PR #{pr['number']}: rocket without a record; ignoring")
                continue
            reviews = api(f"repos/{REPO}/pulls/{pr['number']}/reviews?per_page=100")
            author = (pr.get("user") or {}).get("login")
            if not trusted_head_approval(reviews, pr["head"]["sha"], r, author):
                print(f"PR #{pr['number']}: no trusted exact-head approval; manual path")
                if not DRY:
                    comment(
                        pr["number"],
                        "No approval review on the current head predates the Boss's rocket "
                        "reaction, so the rocket was not bound to a commit and the merge "
                        "stays manual. React again once the current head is approved.\n\n"
                        + rocket_marker(r["id"], "none", "dropped")
                        + "\n\n## Action Items\nNone",
                    )
                    seen[str(r["id"])] = now
                actions += 1
                continue
            print(f"PR #{pr['number']}: Boss rocket -> merge when green")
            if not DRY:
                comment(
                    pr["number"],
                    f"Rocket recorded for head {pr['head']['sha'][:7]}; merges when green "
                    "only if that head is unchanged.\n\n"
                    + rocket_marker(r["id"], pr["head"]["sha"], "recorded")
                    + "\n\n## Action Items\nNone",
                )
            pending[str(pr["number"])] = {
                "reaction_id": r["id"],
                "at": now,
                "sha": pr["head"]["sha"],
            }
            seen[str(r["id"])] = now
            actions += 1

    # Land pending rocket merges once green.
    for num_str in list(pending):
        n = int(num_str)
        if n not in open_nums:
            print(f"PR #{n}: closed or merged before the rocket landed; dropping")
            del pending[num_str]
            continue
        if actions >= MAX_ACTIONS:
            continue
        pr = api(f"repos/{REPO}/pulls/{n}")
        wanted = pending[num_str].get("sha")
        sha = pr["head"]["sha"]
        if not wanted:
            # Queued before the rocket recorded the reviewed head: with no SHA on
            # record, nothing proves the current head is what the Boss approved.
            print(
                f"PR #{n}: pending rocket predates head recording; dropping, needs a fresh rocket"
            )
            if not DRY:
                comment(
                    n,
                    "This merge was queued before the reviewed head was recorded, so there "
                    "is no commit on record to merge safely. React again on the current "
                    "head to approve it.\n\n"
                    + rocket_marker(pending[num_str].get("reaction_id", 0), "none", "dropped")
                    + "\n\n## Action Items\nNone",
                )
                del pending[num_str]
            continue
        if sha != wanted:
            print(
                f"PR #{n}: head moved since the rocket ({wanted[:7]} -> {sha[:7]}); dropping the pending merge"
            )
            if not DRY:
                comment(
                    n,
                    "The head changed after the Boss's rocket reaction, so the queued merge was dropped. React again on the current head to approve it.\n\n"
                    + rocket_marker(pending[num_str].get("reaction_id", 0), "none", "dropped")
                    + "\n\n## Action Items\nNone",
                )
                del pending[num_str]
            continue
        runs = api(f"repos/{REPO}/commits/{sha}/check-runs?per_page=100")["check_runs"]
        reviews = api(f"repos/{REPO}/pulls/{n}/reviews?per_page=100")
        ready, why = merge_decision(pr, runs, reviews)
        if not ready:
            print(f"PR #{n}: rocket pending ({why})")
            continue
        print(f"PR #{n}: rocket merge landing ({why})")
        if not DRY:
            r = subprocess.run(
                [
                    "gh",
                    "pr",
                    "merge",
                    str(n),
                    "--repo",
                    REPO,
                    "--squash",
                    "--match-head-commit",
                    sha,
                ],
                capture_output=True,
                text=True,
            )
            if r.returncode != 0:
                print(f"::warning::PR #{n}: merge failed: {(r.stderr or r.stdout).strip()[:200]}")
                continue
            comment(n, "Merged on the Boss's rocket reaction.\n\n## Action Items\nNone")
            del pending[num_str]
            actions += 1

    state["seen"] = dict(list(seen.items())[-500:])
    if not DRY:
        save_state(state)
    print(
        f"reaction pass done: {actions} actions, {len(pending)} merges pending"
        + (" (dry run)" if DRY else "")
    )


def run():
    try:
        return main()
    except RuntimeError as e:
        print(f"::error::reaction pass failed: {e}")
        sys.exit(1)


if __name__ == "__main__":
    run()
