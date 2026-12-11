#!/usr/bin/env python3
"""Admiral Worlock tracker close: closes a tracking issue once all the work that says "Part of" it is done. NO AI.

GitHub closes an issue only for "Closes #N". A tracking issue that PRs reference with "Part of #N" stays open
after the last PR merges. An open issue in REPO is closed as completed when ALL of this holds:
  - at least one PR in any repo the app can see says "Part of #N" (or "Part of owner/repo#N") for it,
    every such PR is merged or closed, and at least one is merged;
  - every such PR was written by an agent account (AGENT_LOGINS, default mindfazer and VetchTheSpy);
  - the issue has no open sub-issues and no unchecked checkbox outside its Action Items section;
  - it has no no-chief or digest label.
One comment lists the PRs. At most MAX_CLOSES (3) per run.

Environment: GH_TOKEN, REPO, optional AGENT_LOGINS (comma separated), MAX_CLOSES. Flag: --dry-run
"""

import json
import os
import re
import subprocess
import sys

SKIP_LABELS = ("no-chief", "digest")
REF = re.compile(r"((?:[\w.-]+/)?[\w.-]*)#(\d+)")
CODE = re.compile(r"```.*?```|`[^`\n]*`", re.S)
QUOTED = re.compile(r'"[^"\n]*"|[\u201c][^\u201d\n]*[\u201d]')


def part_of_refs(body, pr_repo):
    """The (repo, number) pairs a text names after 'Part of'. A bare #N means pr_repo; a bare name means hothsys/name.
    Code spans, fenced blocks and quoted spans are ignored, so a quoted example cannot create a link.
    The phrase must stand alone: "counterpart of" is not "Part of"."""
    text = QUOTED.sub(" ", CODE.sub(" ", body or ""))
    out = set()
    for m in re.finditer(r"\bpart of\s+([^\n]*)", text, re.I):
        segment = re.split(r"\.(?:\s|$)", m.group(1))[0]
        for prefix, num in REF.findall(segment):
            repo = pr_repo if not prefix else (prefix if "/" in prefix else "hothsys/" + prefix)
            out.add((repo, int(num)))
    return out


def checkboxes_left(body):
    """True when an unchecked checkbox remains outside the Action Items section."""
    head = re.split(r"(?im)^(?:#{1,6}\s*|\*\*)action items", body or "")[0]
    return bool(re.search(r"(?m)^\s*[-*]\s*\[ \]", head))


def open_subissues(issue):
    s = issue.get("sub_issues_summary") or {}
    return s.get("total", 0) - s.get("completed", 0) > 0


def decide(issue, repo, linked, agents):
    """(close?, reason). linked is a list of dicts: number, repo, state, merged, author."""
    labels = [label["name"] for label in issue.get("labels", [])]
    if any(name in SKIP_LABELS for name in labels):
        return False, "opted out by label"
    if not linked:
        return False, "no PR says Part of this issue"
    if any(p["state"] == "open" for p in linked):
        return False, "a linked PR is still open"
    if not any(p["merged"] for p in linked):
        return False, "no linked PR merged"
    if any(p["author"] not in agents for p in linked):
        return False, "a linked PR is not from an agent"
    if open_subissues(issue):
        return False, "open sub-issues"
    if checkboxes_left(issue.get("body")):
        return False, "unchecked checkbox outside Action Items"
    return True, "all linked PRs done"


def comment_text(linked):
    prs = ", ".join(
        f"{p['repo']}#{p['number']:d}"
        for p in sorted(linked, key=lambda p: (p["repo"], p["number"]))
    )
    return f"Closing: every PR that was part of this is merged ({prs}).\n\n**Action Items**\nNone"


# ---------- GitHub I/O ----------
def gh(args, check=True):
    r = subprocess.run(["gh", *args], capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(
            "gh {} failed: {}".format(" ".join(args[:3]), (r.stderr or r.stdout).strip()[:300])
        )
    return r.stdout


def api_json(path):
    return json.loads(gh(["api", path]))


def main():
    dry = "--dry-run" in sys.argv
    repo = os.environ["REPO"]
    agents = set(
        a.strip()
        for a in os.environ.get("AGENT_LOGINS", "mindfazer,VetchTheSpy").split(",")
        if a.strip()
    )
    cap = int(os.environ.get("MAX_CLOSES", "3"))
    index = {}
    owner = repo.split("/")[0]
    for r in api_json(f"orgs/{owner}/repos?per_page=100&type=all"):
        if r.get("archived"):
            continue
        try:
            prs = api_json(
                "repos/{}/pulls?state=all&sort=updated&direction=desc&per_page=100".format(
                    r["full_name"]
                )
            )
        except Exception as e:
            print("{}: skipped ({})".format(r["full_name"], e))
            continue
        for pr in prs:
            info = {
                "number": pr["number"],
                "repo": r["full_name"],
                "state": pr["state"],
                "merged": bool(pr.get("merged_at")),
                "author": (pr.get("user") or {}).get("login", ""),
            }
            for ref in part_of_refs(pr.get("body"), r["full_name"]):
                index.setdefault(ref, []).append(info)
    closed = 0
    for issue in api_json(f"repos/{repo}/issues?state=open&per_page=100"):
        if closed >= cap:
            break
        if "pull_request" in issue:
            continue
        n = issue["number"]
        ok, why = decide(issue, repo, index.get((repo, n), []), agents)
        if not ok:
            continue
        print(f"#{n:d}: close ({why})")
        if not dry:
            gh(
                [
                    "api",
                    "-X",
                    "POST",
                    f"repos/{repo}/issues/{n:d}/comments",
                    "-f",
                    "body=" + comment_text(index[(repo, n)]),
                ]
            )
            gh(
                [
                    "api",
                    "-X",
                    "PATCH",
                    f"repos/{repo}/issues/{n:d}",
                    "-f",
                    "state=closed",
                    "-f",
                    "state_reason=completed",
                ]
            )
        closed += 1
    print(f"done, {closed:d} closed{' (dry run)' if dry else ''}")


def run():
    """chief.py subcommand entry: identical to running chief-close-trackers.py."""
    main()


if __name__ == "__main__":
    run()
