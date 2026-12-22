#!/usr/bin/env python3
"""Admiral Worlock unblock notice: tells an issue's assignee when everything it was waiting on is done. NO AI.

An open, assigned issue names its blockers in one of two explicit ways, nothing is guessed from prose:
  - GitHub's "blocked by" relationship on the issue, or
  - a `Blocked by` or `Depends on` line such as `Blocked by: owner/repo#N, #M` in the issue body or in an assignee's latest comment that has one.
    A bare #N means the same repo. The newest such line wins.
When every blocker is closed (an issue closed, a PR merged or closed), the admiral posts one comment that mentions the
assignees. The notice carries a marker with the blocker list, so it is posted once per set of blockers, decided in code
from our own earlier comments. Its Action Items name the assignee, not the Boss, so the next board run (chief-board.py,
which reads the last comment) moves the card out of Blocked.

Environment: GH_TOKEN, REPO, optional BOT_LOGIN, MAX_NOTICES (5). Flag: --dry-run
"""

import hashlib
import json
import os
import re
import subprocess
import sys

MARK = "<!-- admiral-worlock-unblock blockers=%s -->"
REF = re.compile(r"(?:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+))?#(\d+)")
LINE = re.compile(
    r"^[ \t>*-]*(?:blocked[ \t]+by|depends?[ \t]+on)"
    r"(?:[ \t]*:[ \t]*|[ \t]+(?=(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)?#\d))"
    r"([^\r\n]+)\r?$",
    re.I | re.M,
)


def parse_refs(text, repo):
    """Blockers named by the newest blocker declaration in text, as sorted 'owner/repo#N' strings. [] when none or malformed."""
    lines = [match.group(1) for match in LINE.finditer(text or "")]
    if not lines:
        return []
    refs = {f"{m.group(1) or repo}#{m.group(2)}" for m in REF.finditer(lines[-1])}
    return sorted(refs)


def declared_refs(issue, comments, repo):
    """The newest blocker declaration among the issue body and the assignees' comments."""
    assignees = {a["login"] for a in issue.get("assignees", [])}
    found = parse_refs(issue.get("body"), repo)
    for c in comments:
        if (c.get("user") or {}).get("login") in assignees:
            refs = parse_refs(c.get("body"), repo)
            if refs:
                found = refs
    return found


def blocker_key(refs):
    return ",".join(sorted(set(refs)))


def marker_for(key):
    """The notice marker carries a hash of the blocker set, never the refs
    themselves, so a blocker in another repo is not named here."""
    return MARK % hashlib.sha256(key.encode()).hexdigest()


def already_noticed(comments, key, bot):
    # The plain-ref marker is the pre-hash form; honoring our own old
    # notices avoids a duplicate, and it names nothing new.
    needles = (marker_for(key), MARK % key)
    return any(
        (c.get("user") or {}).get("login") == bot
        and any(needle in (c.get("body") or "") for needle in needles)
        for c in comments
    )


def wants_notice(issue):
    """Open issue, not a PR, has an assignee, not a digest."""
    if "pull_request" in issue or issue.get("state") != "open":
        return False
    if not issue.get("assignees"):
        return False
    return "digest" not in {label["name"] for label in issue.get("labels", [])}


def notice_text(repo, number, assignees, done):
    """done: list of (ref, 'merged'|'closed'). Blockers in another repo are
    never named and their status is never stated: that repo may be private,
    and this comment may not be."""
    who = ", ".join("@" + a for a in assignees)
    if all(r.rsplit("#", 1)[0] == repo for r, _ in done):
        names = " and ".join(r for r, _ in done)
        what = done[0][1] if len(done) == 1 else "are done"
        sentence = f"{names} {what}, {repo}#{number:d} is unblocked, {who}."
    else:
        sentence = f"All blockers are done, {repo}#{number:d} is unblocked, {who}."
    return "\n".join(
        [
            marker_for(blocker_key([r for r, _ in done])),
            sentence,
            "",
            "## Action Items",
            f"- [ ] {who}: continue {repo}#{number:d}.",
        ]
    )


def blocker_status(ref, get):
    """('open'|'merged'|'closed'|'unknown') for owner/repo#N. get(path) returns parsed JSON or None."""
    repo, num = ref.split("#")
    issue = get(f"repos/{repo}/issues/{num}")
    if not isinstance(issue, dict) or "state" not in issue:
        return "unknown"  # a 404 body has no state
    if issue.get("state") == "open":
        return "open"
    if "pull_request" in issue:
        pr = get(f"repos/{repo}/pulls/{num}")
        return "merged" if pr and pr.get("merged") else "closed"
    return "closed"


def evaluate(repo, issue, comments, relation_refs, get, bot):
    """Return (key, done) when a notice is due, else None."""
    refs = sorted(set(declared_refs(issue, comments, repo)) | set(relation_refs))
    if not refs:
        return None
    done = []
    for r in refs:
        s = blocker_status(r, get)
        if s in ("open", "unknown"):
            return None
        done.append((r, s))
    key = blocker_key(refs)
    if already_noticed(comments, key, bot):
        return None
    return key, done


# ---------- GitHub I/O ----------
def gh(args, check=True):
    r = subprocess.run(["gh", *args], capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(
            "gh {} failed: {}".format(" ".join(args[:3]), (r.stderr or r.stdout).strip()[:300])
        )
    return r.stdout


def get_json(path):
    r = gh(["api", path], check=False)
    try:
        return json.loads(r)
    except ValueError:
        return None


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


def relation_refs(repo, number):
    """Blockers from GitHub's "blocked by" relationship; [] when the endpoint says nothing or fails."""
    data = get_json(f"repos/{repo}/issues/{number:d}/dependencies/blocked_by")
    if not isinstance(data, list):
        return []
    return [
        f"{d['repository']['full_name'] if d.get('repository') else repo}#{d['number']:d}"
        for d in data
    ]


def main():
    dry = "--dry-run" in sys.argv
    repo = os.environ["REPO"]
    bot = os.environ.get("BOT_LOGIN", "admiral-worlock[bot]")
    cap = int(os.environ.get("MAX_NOTICES", "5"))
    sent = 0
    for issue in api_list(f"repos/{repo}/issues?state=open&per_page=100"):
        if sent >= cap:
            break
        n = issue["number"]
        try:
            if not wants_notice(issue):
                continue
            comments = api_list(f"repos/{repo}/issues/{n:d}/comments?per_page=100")
            due = evaluate(repo, issue, comments, relation_refs(repo, n), get_json, bot)
            if not due:
                continue
            key, done = due
            body = notice_text(repo, n, [a["login"] for a in issue["assignees"]], done)
            print(f"#{n:d}: unblock notice ({key})")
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
