#!/usr/bin/env python3
"""Admiral Worlock conflict handler: rebases agent-authored conflicted PRs, notices the rest. NO AI.

An open PR from a branch in the same repo, not a draft and not labeled no-chief or needs-human, is conflicted
when GitHub reports mergeable_state "dirty". GitHub computes that lazily: a null mergeable means "not known yet",
so the PR is skipped this run and looked at again on the next one.
A conflicted PR authored by an agent login (AGENT_LOGINS) gets one rebase attempt per head commit: rebase the
head branch on the base ref, force-push with --force-with-lease, and comment that it happened. A rebase that
does not apply cleanly falls back to the notice, with the conflicting files listed. Every other conflicted PR
gets the notice, unchanged. Either comment carries the head marker, so a push that still conflicts gets one new
attempt and a PR that keeps conflicting on the same head is left alone.

Environment: GH_TOKEN, CONFLICT_NOTICE_TOKEN (caller-repo PR write), REPO,
optional BOT_LOGIN, AGENT_LOGINS (comma-separated, default "mindfazer"),
MAX_NOTICES (5). Flag: --dry-run
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

MARK = "<!-- admiral-worlock-conflict head=%s -->"
SKIP_LABELS = ("no-chief", "needs-human")
DEFAULT_AGENTS = "mindfazer"
NOTICE_TOKEN = "CONFLICT_NOTICE_TOKEN"


class NoticeNotConfirmed(RuntimeError):
    """A fixed, safe-to-report notice failure."""


def already_noticed(comments, head, bot):
    """True when we already posted a conflict notice for this head commit."""
    needle = MARK % head
    for comment in comments:
        if not isinstance(comment, dict):
            raise ValueError("incomplete comment evidence")
        user = comment.get("user")
        body = comment.get("body")
        if (user is not None and not isinstance(user, dict)) or not isinstance(body, str):
            raise ValueError("incomplete comment evidence")
        if user is not None and user.get("login") == bot and needle in body:
            return True
    return False


def wants_notice(pr, detail):
    """True when the PR is open, non-draft, same-repo, not opted out, and known to conflict."""
    if pr.get("draft"):
        return False
    if any(label["name"] in SKIP_LABELS for label in pr.get("labels", [])):
        return False
    return detail.get("mergeable") is False and detail.get("mergeable_state") == "dirty"


def notice_text(author, head, base, conflict_files=()):
    lines = [
        MARK % head,
        f"This PR has merge conflicts with `{base}`. @{author}, please rebase or merge `{base}` and push.",
    ]
    if conflict_files:
        lines += ["", "Conflicting files:"] + [f"- `{f}`" for f in conflict_files]
    lines += [
        "",
        "## Action Items",
        f"- [ ] @{author}: resolve the conflicts.",
    ]
    return "\n".join(lines)


def rebase_text(author, branch, head, base):
    return "\n".join(
        [
            MARK % head,
            f"This PR had merge conflicts with `{base}`. I rebased `{branch}` on `{base}` and force-pushed; "
            "the conflicts are resolved.",
            "",
            "## Action Items",
            "None",
        ]
    )


def git(args, cwd=None):
    """One git call; the token stays in the remote URL and is never printed."""
    env = dict(shared_env(), GIT_TERMINAL_PROMPT="0")
    return subprocess.run(["git", *args], capture_output=True, text=True, cwd=cwd, env=env)


def try_rebase(repo, branch, base, head_sha, run=git):
    """Rebase origin/branch onto origin/base and force-push with lease.

    Returns (True, []) when the branch was rebased and pushed, (False, [conflicting files]) otherwise.
    `run` is injectable for tests.
    """
    token = os.environ["GH_TOKEN"]
    tmp = tempfile.mkdtemp(prefix="admiral-rebase-")
    try:
        url = f"https://x-access-token:{token}@github.com/{repo}.git"
        r = run(["clone", "--no-checkout", "--quiet", url, tmp])
        if r.returncode != 0:
            return False, []
        steps = [
            ["fetch", "--quiet", "origin", base, branch],
            ["checkout", "--quiet", branch],
            [
                "-c",
                "user.name=admiral-worlock[bot]",
                "-c",
                "user.email=admiral-worlock[bot]@users.noreply.github.com",
                "rebase",
                "--quiet",
                f"origin/{base}",
            ],
        ]
        for args in steps:
            r = run(args, cwd=tmp)
            if r.returncode != 0:
                if args[-2] == "rebase" or "rebase" in args:
                    files = [
                        line.strip()
                        for line in run(
                            ["diff", "--name-only", "--diff-filter=U"], cwd=tmp
                        ).stdout.splitlines()
                        if line.strip()
                    ]
                    run(["rebase", "--abort"], cwd=tmp)
                    return False, files
                return False, []
        r = run(
            [
                "push",
                "--quiet",
                f"--force-with-lease=refs/heads/{branch}:{head_sha}",
                "origin",
                branch,
            ],
            cwd=tmp,
        )
        return (r.returncode == 0), []
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------- GitHub I/O ----------
def shared_env():
    return {key: value for key, value in os.environ.items() if key != NOTICE_TOKEN}


def gh(args, check=True):
    r = subprocess.run(["gh", *args], capture_output=True, text=True, env=shared_env())
    if check and r.returncode != 0:
        raise RuntimeError(
            "gh {} failed: {}".format(" ".join(args[:3]), (r.stderr or r.stdout).strip()[:300])
        )
    return r.stdout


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


def verified_notice(comment, repo, number, body, bot):
    if not isinstance(comment, dict):
        return False
    user = comment.get("user")
    ident = comment.get("id")
    return (
        isinstance(user, dict)
        and type(ident) is int
        and ident > 0
        and user.get("login") == bot
        and user.get("type") == "Bot"
        and comment.get("issue_url") == f"https://api.github.com/repos/{repo}/issues/{number:d}"
        and comment.get("body") == body  # includes the exact head marker
    )


def post_notice(repo, number, body, bot):
    """Send at most one POST. Read uncertain delivery with the existing read token."""
    token = os.environ.get(NOTICE_TOKEN, "").strip()
    if not token:
        raise NoticeNotConfirmed("caller repository PR-write token is unavailable")
    path = f"repos/{repo}/issues/{number:d}/comments"
    failure = "POST receipt not verified"
    try:
        result = subprocess.run(
            ["gh", "api", "-X", "POST", path, "-f", "body=" + body],
            capture_output=True,
            text=True,
            errors="replace",
            env=dict(shared_env(), GH_TOKEN=token),
        )
        if result.returncode == 0:
            if verified_notice(json.loads(result.stdout), repo, number, body, bot):
                return
        else:
            match = re.search(r"\(HTTP ([45][0-9]{2})\)", result.stderr)
            if match:
                failure = f"POST failed (HTTP {match[1]})"
                if match[1] in {"401", "403", "404", "410", "422"}:
                    raise NoticeNotConfirmed(failure)
    except (OSError, ValueError, TypeError):
        pass  # Transport or output was inconclusive. Do not send another POST.
    comments = api_list(path + "?per_page=100")
    matches = [comment for comment in comments if verified_notice(comment, repo, number, body, bot)]
    if len(matches) != 1:
        raise NoticeNotConfirmed(f"{failure}; no unique live receipt, no same-run retry")


def main():
    dry = "--dry-run" in sys.argv
    repo = os.environ["REPO"]
    bot = os.environ.get("BOT_LOGIN", "admiral-worlock[bot]")
    agents = {
        a.strip() for a in os.environ.get("AGENT_LOGINS", DEFAULT_AGENTS).split(",") if a.strip()
    }
    cap = int(os.environ.get("MAX_NOTICES", "5"))
    sent = 0
    failed = 0
    for pr in api_list(f"repos/{repo}/pulls?state=open&per_page=100"):
        if sent >= cap:
            break
        n = None
        try:
            if isinstance(pr, dict) and type(pr.get("number")) is int:
                n = pr["number"]
            if n is None or n < 1 or not isinstance(pr.get("head"), dict):
                raise ValueError("incomplete PR list evidence")
            head_repo = pr["head"].get("repo")
            if head_repo is None:
                continue
            if not isinstance(head_repo, dict) or not isinstance(head_repo.get("full_name"), str):
                raise ValueError("incomplete PR repository evidence")
            if head_repo["full_name"] != repo:
                continue
            detail = json.loads(gh(["api", f"repos/{repo}/pulls/{n:d}"]))
            if not isinstance(detail, dict) or not isinstance(detail.get("head"), dict):
                raise ValueError("incomplete PR detail")
            head = pr["head"]["sha"]
            live_head = detail["head"]
            live_repo = live_head.get("repo")
            if (
                not wants_notice(detail, detail)
                or live_head.get("sha") != head
                or not isinstance(live_repo, dict)
                or live_repo.get("full_name") != repo
                or detail.get("state") != "open"
            ):
                continue
            comments = api_list(f"repos/{repo}/issues/{n:d}/comments?per_page=100")
            if already_noticed(comments, head, bot):
                continue
            author = detail["user"]["login"]
            branch = live_head["ref"]
            base = detail["base"]["ref"]
            if author in agents:
                if dry:
                    print(f"#{n:d}: would attempt rebase of {branch} on {base} for @{author}")
                    sent += 1
                    continue
                ok, files = try_rebase(repo, branch, base, head)
                if ok:
                    body = rebase_text(author, branch, head, base)
                    print(f"#{n:d}: rebased {branch} on {base} for @{author} on {head[:7]}")
                else:
                    body = notice_text(author, head, base, files)
                    print(
                        f"#{n:d}: rebase failed, notice for @{author} on {head[:7]} ({len(files)} conflicting file(s))"
                    )
            else:
                body = notice_text(author, head, base)
                print(f"#{n:d}: conflict notice for @{author} on {head[:7]}")
            if not dry:
                post_notice(repo, n, body, bot)
            sent += 1
        except NoticeNotConfirmed as e:
            failed += 1
            print(f"::error::#{n:d}: conflict notice not confirmed: {e}")
        except (OSError, KeyError, TypeError, ValueError, RuntimeError):
            failed += 1
            target = f"#{n:d}" if n is not None else "unidentified PR"
            print(
                f"::error::{target}: conflict notice not confirmed: could not verify GitHub evidence"
            )
    print(f"done, {sent:d} notice(s){' (dry run)' if dry else ''}; {failed:d} not confirmed")
    return int(bool(failed))


def run():
    return main()


if __name__ == "__main__":
    run()
