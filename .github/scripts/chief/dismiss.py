#!/usr/bin/env python3
"""Admiral Worlock CodeQL dismissal, one-tap approval (#403). NO AI.

A dismissal question on a PR (from an agent or Admiral: the alert, the rule, why
it is a false positive) is approved when the owner gives it a thumbs-up reaction
or answers with a reply that starts with "yes". Only then, and only for the rule
ids the question names, are the open alerts on the PR head ref dismissed through
the code-scanning API with the false-positive reason, followed by one line on
the PR saying what was dismissed.

Guards: only the owner's own account counts, only a reaction on that question
comment or his "yes" reply after it counts, and only false-positive dismissals
go this route. A real finding or any doubt stays a typed needs-human decision.
Known limit: issue comments are flat, so the "yes" path can only check that his
reply came after the question, not that it answers it; the thumbs-up path is
bound to the exact question comment. When a PR carries more than one open
question, wait for the thumbs-up.

Environment: GH_TOKEN (App token; Code scanning alerts: write or the dismissals are
skipped with a warning), REPO (owner/name), BOSS_LOGIN (hgosalia).
"""

import json
import os
import re
import subprocess
import sys

REPO = os.environ["REPO"]
BOSS = os.environ.get("BOSS_LOGIN", "hgosalia")
AGENTS = {"mindfazer", "VetchTheSpy", "admiral-worlock[bot]"}
DONE_MARK = "admiral-worlock-dismissal-done"
BOT = "admiral-worlock[bot]"
QUESTION_RE = re.compile(r"dismiss", re.I)
ALERT_RE = re.compile(r"codeql|code scanning|alert", re.I)
YES_RE = re.compile(r"^\s*yes\b", re.I)
RULE_RE = re.compile(r"\b(?:py|js|actions|rb|go|java|cpp|cs|swift|kotlin|rust)/[a-z0-9-]+")


def api(path, method="GET", payload=None, quiet=False):
    cmd = ["gh", "api", "-X", method, path]
    if payload is not None:
        cmd += ["--input", "-"]
    r = subprocess.run(
        cmd,
        input=json.dumps(payload) if payload is not None else None,
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        if not quiet:
            raise RuntimeError((r.stderr or r.stdout).strip()[:300])
        return None
    return json.loads(r.stdout) if r.stdout.strip() else {}


def api_list(path):
    """Return every page of a list endpoint, or raise before acting on a partial read."""
    try:
        r = subprocess.run(
            ["gh", "api", "--method", "GET", "--paginate", "--slurp", path],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"complete GitHub list timed out: {path}") from exc
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[:300])
    try:
        pages = json.loads(r.stdout)
    except ValueError as exc:
        raise RuntimeError(f"invalid response for complete GitHub list: {path}") from exc
    if not isinstance(pages, list) or not pages or not all(isinstance(p, list) for p in pages):
        raise RuntimeError(f"incomplete response for GitHub list: {path}")
    seen = set()
    for page in pages:
        for row in page:
            identity = row.get("id") if isinstance(row, dict) else None
            if type(identity) is not int or identity <= 0 or identity in seen:
                raise RuntimeError(f"invalid or repeated item in GitHub list: {path}")
            seen.add(identity)
    return [item for page in pages for item in page]


def find_questions(comments):
    """Dismissal questions from the agents, newest last, skipping answered ones.
    The DONE marker is scoped per question, so a second question on the same PR
    still gets its own round."""
    # Only a done marker the Admiral itself posted closes a question.
    done_ids = {
        m.group(1)
        for c in comments
        if (c.get("user") or {}).get("login") == BOT
        for m in [re.search(DONE_MARK + r"-(\d+)", c.get("body") or "")]
        if m
    }
    out = []
    for c in comments:
        body = c.get("body") or ""
        if str(c["id"]) in done_ids or (
            (c.get("user") or {}).get("login") == BOT and DONE_MARK in body
        ):
            continue
        if c["user"]["login"] in AGENTS and QUESTION_RE.search(body) and ALERT_RE.search(body):
            out.append(c)
    return out


def approved(pr_comments, question, allow_yes=True):
    """The owner's thumbs-up on the question, or, when it is the only open
    question, his 'yes' reply after it. A yes cannot say which of several
    questions it answers, so those wait for the thumbs-up."""
    reacts = api_list(f"repos/{REPO}/issues/comments/{question['id']}/reactions?per_page=100")
    for r in reacts:
        if r["user"]["login"] == BOSS and r["content"] == "+1":
            return "thumbs-up"
    if not allow_yes:
        return None
    for c in pr_comments:
        if (
            c["user"]["login"] == BOSS
            and c["created_at"] > question["created_at"]
            and YES_RE.match(c.get("body") or "")
        ):
            return "yes reply"
    return None


def plan_dismissal(pr, question):
    """Read-only: the open alerts this approved question would dismiss, or None to skip."""
    alerts = api(
        f"repos/{REPO}/code-scanning/alerts?state=open&ref=refs/pull/{pr['number']}/head&per_page=100",
        quiet=True,
    )
    if not isinstance(alerts, list):
        print(
            f"::warning::could not read code-scanning alerts for PR #{pr['number']} (App needs Code scanning alerts: write); skipped"
        )
        return None
    rules = set(RULE_RE.findall(question.get("body") or ""))
    if not rules:
        print(
            f"::warning::dismissal question on PR #{pr['number']} names no rule ids; refusing to dismiss every open alert"
        )
        return None
    todo = [a for a in alerts if a["rule"]["id"] in rules]
    if not todo:
        print(
            f"PR #{pr['number']}: approval found but no open alert matches the question; nothing to dismiss"
        )
        return None
    return todo


def apply_dismissal(pr, question, how, todo):
    """Effects only: dismiss the planned alerts, then post the done line."""
    for a in todo:
        r = api(
            f"repos/{REPO}/code-scanning/alerts/{a['number']}",
            "PATCH",
            {
                "state": "dismissed",
                "dismissed_reason": "false positive",
                "dismissed_comment": f"Authorized by {BOSS} {how} on the dismissal question (PR #{pr['number']}, comment {question['id']}), one-tap rule from .github#403.",
            },
            quiet=True,
        )
        if r is None:
            print(
                f"::warning::dismissal of alert {a['number']} failed (App needs Code scanning alerts: write); skipped"
            )
            return
        print(f"dismissed alert {a['number']} ({a['rule']['id']})")
    rules_txt = ", ".join(sorted({a["rule"]["id"] for a in todo}))
    api(
        f"repos/{REPO}/issues/{pr['number']}/comments",
        "POST",
        {
            "body": f"<!-- {DONE_MARK}-{question['id']} -->\nDismissed: {len(todo)} alert{'s' if len(todo) != 1 else ''} "
            f"({rules_txt}) as false positives, authorized by the owner's {how} on the dismissal question.\n\n"
            f"## Action Items\n- [ ] None."
        },
    )


def collect_plan():
    """Complete read-only pass over every open PR before any write.

    Any incomplete PR, comment, or reaction list raises here, so main never
    reaches the effects phase on a partial read: an error on a later PR or
    question cannot leave an earlier dismissal already written.
    """
    plan = []
    planned_alerts = set()
    prs = api_list(f"repos/{REPO}/pulls?state=open&per_page=100")
    for pr in prs:
        comments = api_list(f"repos/{REPO}/issues/{pr['number']}/comments?per_page=100")
        questions = find_questions(comments)
        for q in questions:
            how = approved(comments, q, allow_yes=len(questions) == 1)
            if not how:
                continue
            print(f"PR #{pr['number']}: dismissal question {q['id']} approved by {BOSS} ({how})")
            todo = plan_dismissal(pr, q)
            if not todo:
                continue
            todo = [a for a in todo if a["number"] not in planned_alerts]
            if not todo:
                continue
            planned_alerts.update(a["number"] for a in todo)
            plan.append((pr, q, how, todo))
    return plan


def main():
    for pr, q, how, todo in collect_plan():
        apply_dismissal(pr, q, how, todo)


def run():
    try:
        return main()
    except RuntimeError as e:
        print(f"::error::dismissal pass failed: {e}")
        sys.exit(1)


if __name__ == "__main__":
    run()
