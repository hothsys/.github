#!/usr/bin/env python3
"""Admiral Worlock reaction trigger (#416). NO AI.

One tap replaces the typed trigger words:
  - Issue comments: the Boss's thumbs-up on the LATEST comment of an open issue
    means ready/proceed, exactly as typing "@admiral-worlock ready" does: the
    Admiral posts "Unblocked." with an empty Action Items block, which clears an
    open Boss item on the board.
  - PR bodies: the Boss's rocket on an open PR body means merge when green: once
    CI is green, no changes are requested, and the PR is not a draft and not in
    conflict, the Admiral squash-merges against the exact head commit, like the
    gate's stage-2 bot merge.

Record-and-skip: a state file records (reaction id, user), so each reaction acts
exactly once, and remembers rocket reactions until the merge lands. Only the
Boss's own account triggers anything; every other reaction is ignored. v1 scope
is Boss-only; widening is a later, deliberate step.

Environment: GH_TOKEN, REPO (owner/name), BOSS_LOGIN (hgosalia),
optional CHIEF_REACT_STATE, MAX_ACTIONS (5). Flag: --dry-run
"""

import json
import os
import subprocess
import sys
import time

REPO = os.environ["REPO"]
BOSS = os.environ.get("BOSS_LOGIN", "hgosalia")
DRY = "--dry-run" in sys.argv
MAX_ACTIONS = int(os.environ.get("MAX_ACTIONS", "5"))
STATE = os.environ.get("CHIEF_REACT_STATE", "/tmp/chief-react-state.json")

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


def comment(number, body):
    api(f"repos/{REPO}/issues/{number}/comments", "POST", {"body": body})


def main():
    state = load_state()
    seen = state["seen"]
    pending = state["pending_merges"]
    now = int(time.time())
    actions = 0

    # Issue mapping: thumbs-up on the latest comment = ready/proceed.
    issues = api(f"repos/{REPO}/issues?state=open&per_page=100")
    for i in issues:
        if "pull_request" in i or actions >= MAX_ACTIONS:
            continue
        labels = {lb["name"] for lb in i.get("labels", [])}
        if "digest" in labels:
            continue
        comments = api(f"repos/{REPO}/issues/{i['number']}/comments?per_page=100")
        if not comments:
            continue
        latest = max(comments, key=lambda c: c["created_at"])
        hits = new_reactions(
            api(f"repos/{REPO}/issues/comments/{latest['id']}/reactions"), READY, seen
        )
        for r in hits:
            print(f"issue #{i['number']}: Boss thumbs-up on the latest comment -> ready")
            if not DRY:
                comment(i["number"], "Unblocked.\n\n## Action Items\nNone")
                seen[str(r["id"])] = now
            actions += 1

    # PR mapping: rocket on the body = merge when green.
    prs = api(f"repos/{REPO}/pulls?state=open&per_page=100")
    open_nums = {pr["number"] for pr in prs}
    for pr in prs:
        if actions >= MAX_ACTIONS:
            break
        hits = new_reactions(api(f"repos/{REPO}/issues/{pr['number']}/reactions"), MERGE, seen)
        for r in hits:
            print(f"PR #{pr['number']}: Boss rocket -> merge when green")
            pending[str(pr["number"])] = {"reaction_id": r["id"], "at": now, "sha": pr["head"]["sha"]}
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
        if wanted and sha != wanted:
            print(f"PR #{n}: head moved since the rocket ({wanted[:7]} -> {sha[:7]}); dropping the pending merge")
            if not DRY:
                comment(
                    n,
                    "The head changed after the Boss's rocket reaction, so the queued merge was dropped. React again on the current head to approve it.\n\n## Action Items\nNone",
                )
"""Admiral Worlock reaction trigger (#416). NO AI.

One tap replaces the typed trigger words:
  - Issue comments: the Boss's thumbs-up on the LATEST comment of an open issue
    means ready/proceed, exactly as typing "@admiral-worlock ready" does: the
    Admiral posts "Unblocked." with an empty Action Items block, which clears an
    open Boss item on the board.
  - PR bodies: the Boss's rocket on an open PR body means merge when green: once
    CI is green, no changes are requested, and the PR is not a draft and not in
    conflict, the Admiral squash-merges against the exact head commit, like the
    gate's stage-2 bot merge.

Record-and-skip: a state file records (reaction id, user), so each reaction acts
exactly once, and remembers rocket reactions until the merge lands. Only the
Boss's own account triggers anything; every other reaction is ignored. v1 scope
is Boss-only; widening is a later, deliberate step.

Environment: GH_TOKEN, REPO (owner/name), BOSS_LOGIN (hgosalia),
optional CHIEF_REACT_STATE, MAX_ACTIONS (5). Flag: --dry-run
"""

import json
import os
import subprocess
import sys
import time

REPO = os.environ["REPO"]
BOSS = os.environ.get("BOSS_LOGIN", "hgosalia")
DRY = "--dry-run" in sys.argv
MAX_ACTIONS = int(os.environ.get("MAX_ACTIONS", "5"))
STATE = os.environ.get("CHIEF_REACT_STATE", "/tmp/chief-react-state.json")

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


def comment(number, body):
    api(f"repos/{REPO}/issues/{number}/comments", "POST", {"body": body})


def main():
    state = load_state()
    seen = state["seen"]
    pending = state["pending_merges"]
    now = int(time.time())
    actions = 0

    # Issue mapping: thumbs-up on the latest comment = ready/proceed.
    issues = api(f"repos/{REPO}/issues?state=open&per_page=100")
    for i in issues:
        if "pull_request" in i or actions >= MAX_ACTIONS:
            continue
        labels = {lb["name"] for lb in i.get("labels", [])}
        if "digest" in labels:
            continue
        comments = api(f"repos/{REPO}/issues/{i['number']}/comments?per_page=100")
        if not comments:
            continue
        latest = max(comments, key=lambda c: c["created_at"])
        hits = new_reactions(
            api(f"repos/{REPO}/issues/comments/{latest['id']}/reactions"), READY, seen
        )
        for r in hits:
            print(f"issue #{i['number']}: Boss thumbs-up on the latest comment -> ready")
            if not DRY:
                comment(i["number"], "Unblocked.\n\n## Action Items\nNone")
                seen[str(r["id"])] = now
            actions += 1

    # PR mapping: rocket on the body = merge when green.
    prs = api(f"repos/{REPO}/pulls?state=open&per_page=100")
    open_nums = {pr["number"] for pr in prs}
    for pr in prs:
        if actions >= MAX_ACTIONS:
            break
        hits = new_reactions(api(f"repos/{REPO}/issues/{pr['number']}/reactions"), MERGE, seen)
        for r in hits:
            print(f"PR #{pr['number']}: Boss rocket -> merge when green")
            pending[str(pr["number"])] = {"reaction_id": r["id"], "at": now, "sha": pr["head"]["sha"]}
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
        if wanted and sha != wanted:
            print(f"PR #{n}: head moved since the rocket ({wanted[:7]} -> {sha[:7]}); dropping the pending merge")
            if not DRY:
                comment(
                    n,
                    "The head changed after the Boss's rocket reaction, so the queued merge was dropped. React again on the current head to approve it.\n\n## Action Items\nNone",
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
