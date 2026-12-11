#!/usr/bin/env python3
"""Admiral Worlock conflict notice: tells a PR's author when it has merge conflicts. NO AI.

An open PR from a branch in the same repo, not a draft and not labeled no-chief or needs-human, is conflicted
when GitHub reports mergeable_state "dirty". GitHub computes that lazily: a null mergeable means "not known yet",
so the PR is skipped this run and looked at again on the next one.
The notice mentions the PR author and is posted once per head commit, decided in code from the marker in our own
earlier comments. A PR that keeps conflicting on the same head is not commented on again; a push that still
conflicts gets one new notice.

Environment: GH_TOKEN, REPO, optional BOT_LOGIN, MAX_NOTICES (5). Flag: --dry-run
"""

import json
import os
import subprocess
import sys

MARK = "<!-- admiral-worlock-conflict head=%s -->"
SKIP_LABELS = ("no-chief", "needs-human")


def already_noticed(comments, head, bot):
    """True when we already posted a conflict notice for this head commit."""
    needle = MARK % head
    return any(
        (c.get("user") or {}).get("login") == bot and needle in (c.get("body") or "")
        for c in comments
    )


def wants_notice(pr, detail):
    """True when the PR is open, non-draft, same-repo, not opted out, and known to conflict."""
    if pr.get("draft"):
        return False
    if any(label["name"] in SKIP_LABELS for label in pr.get("labels", [])):
        return False
    return detail.get("mergeable") is False and detail.get("mergeable_state") == "dirty"


def notice_text(author, head, base):
    return "\n".join(
        [
            MARK % head,
            f"This PR has merge conflicts with `{base}`. @{author}, please rebase or merge `{base}` and push.",
            "",
            "## Action Items",
            f"- [ ] @{author}: resolve the conflicts.",
        ]
    )


# ---------- GitHub I/O ----------
def gh(args, check=True):
    r = subprocess.run(["gh", *args], capture_output=True, text=True)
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


def main():
    dry = "--dry-run" in sys.argv
    repo = os.environ["REPO"]
    bot = os.environ.get("BOT_LOGIN", "admiral-worlock[bot]")
    cap = int(os.environ.get("MAX_NOTICES", "5"))
    sent = 0
    for pr in api_list(f"repos/{repo}/pulls?state=open&per_page=100"):
        if sent >= cap:
            break
        n = pr["number"]
        if not (pr["head"]["repo"] and pr["head"]["repo"]["full_name"] == repo):
            continue
        try:
            detail = json.loads(gh(["api", f"repos/{repo}/pulls/{n:d}"]))
            if not wants_notice(pr, detail):
                continue
            head = pr["head"]["sha"]
            comments = api_list(f"repos/{repo}/issues/{n:d}/comments?per_page=100")
            if already_noticed(comments, head, bot):
                continue
            body = notice_text(pr["user"]["login"], head, pr["base"]["ref"])
            print(f"#{n:d}: conflict notice for @{pr['user']['login']} on {head[:7]}")
            if not dry:
                gh(
                    [
                        "api",
                        "-X",
                        "POST",
                        f"repos/{repo}/issues/{n:d}/comments",
                        "-f",
                        "body=" + body,
                    ]
                )
            sent += 1
        except Exception as e:
            print(f"#{n:d}: error: {e}")
    print(f"done, {sent:d} notice(s){' (dry run)' if dry else ''}")


def run():
    return main()


if __name__ == "__main__":
    run()
