#!/usr/bin/env python3
"""Admiral Worlock nudge: reminds an agent about stuck work. NO AI, and the cooldown is checked in code.

An item is "stuck" when it is in flight and has had no activity from anyone except Admiral Worlock itself
for a number of hours. In flight means: an open issue assigned to an agent that has a pushed branch type/issue-N-..., or an open PR.
An assigned issue with no branch yet is nudged too, after NO_BRANCH_IDLE_HOURS with no activity from anyone but us (the assignee's own
comments count as activity, so a status reply buys one cooldown, not silence forever), and at most NO_BRANCH_MAX per run.
A branchless issue whose latest non-empty Action Items block names the Boss is never nudged (the board shows it Blocked).
Who gets nudged: the agent the issue is assigned to; for a PR, the agent(s) whose review is requested,
or else the PR's author if that is an agent. Muse gets extra time (it only checks mentions about once an hour
and each of its actions waits for the owner to approve).
A nudge is a plain reminder. It is NOT an order, and it never pre-approves anything.
At most one nudge per item per COOLDOWN_HOURS, decided by comparing timestamps of our own earlier nudges.

Environment: GH_TOKEN, REPO, BOT_LOGIN, INSTINCT_LOGIN, MUSE_LOGIN, optional IDLE_HOURS (3),
MUSE_EXTRA_HOURS (2), COOLDOWN_HOURS (24), MAX_NUDGES (5), NO_BRANCH_IDLE_HOURS (24), NO_BRANCH_MAX (5). Flag: --dry-run
"""
import datetime as dt, json, os, re, subprocess, sys

MARK = "<!-- admiral-worlock-nudge -->"
BRANCH = re.compile(r"^[a-z]+/(?:#|issue-)?(\d+)-")

def waiting_on_boss(item, comments):
    """True when the latest non-empty Action Items block names the Boss: the ball is with him, not the assignee.
    Shares the rule with the board (chief-board.py) so the two never disagree."""
    import importlib.util, pathlib
    spec = importlib.util.spec_from_file_location("chief_board", pathlib.Path(__file__).resolve().parent.parent / "chief-board.py")  # board has not migrated into the package yet
    board = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(board)
    return board.boss_has_action_item([item.get("body")] + [c.get("body") for c in comments])

def parse_ts(s):
    return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)

def hours_between(later, earlier):
    return (later - earlier).total_seconds() / 3600.0

def last_activity(created_at, comments, reviews, commit_times, bot):
    """Latest timestamp of anything except our own comments."""
    times = [parse_ts(created_at)]
    times += [parse_ts(c["created_at"]) for c in comments if (c.get("user") or {}).get("login") != bot]
    times += [parse_ts(r["submitted_at"]) for r in reviews if r.get("submitted_at") and (r.get("user") or {}).get("login") != bot]
    times += [parse_ts(t) for t in commit_times]
    return max(times)

def last_nudge(comments, bot):
    ts = [parse_ts(c["created_at"]) for c in comments if (c.get("user") or {}).get("login") == bot and MARK in (c.get("body") or "")]
    return max(ts) if ts else None

def targets_for(item, cfg):
    """Which agent logins to nudge for this item."""
    agents = {cfg["instinct"]: "instinct", cfg["muse"]: "muse"}
    labels = [l["name"] for l in item.get("labels", [])]
    if any(l in ("needs-human", "no-chief") for l in labels): return []
    if item.get("is_pr"):
        if item.get("draft"): return []
        reviewers = [r["login"] for r in item.get("requested_reviewers", []) if r["login"] in agents]
        if reviewers: return reviewers
        return [item["user"]["login"]] if item["user"]["login"] in agents else []
    for a in item.get("assignees", []):
        if a["login"] in agents: return [a["login"]]
    return []

def decide_nudge(item, now, last_act, last_nudge_ts, cfg):
    """Returns (login, idle_hours) to nudge, or None."""
    targets = targets_for(item, cfg)
    if not targets: return None
    if last_nudge_ts is not None and hours_between(now, last_nudge_ts) < cfg["cooldown"]: return None
    idle = hours_between(now, last_act)
    for login in targets:
        need = cfg["idle"] + (cfg["muse_extra"] if login == cfg["muse"] else 0)
        if not item.get("is_pr") and not item.get("has_branch"):
            need = max(need, cfg.get("no_branch_idle", 24.0))
        if idle >= need: return login, idle
    return None

def nudge_text(login, idle, cfg, branchless=False, reviewer=False):
    if branchless:
        line = "No branch or PR yet after about %d hours. @%s, start the work (branch type/issue-N-description, PR with Closes), or say what blocks you." % (int(idle), login)
        action = "Post a status update."
    elif reviewer:
        line = "No activity for about %d hours. @%s, this PR is waiting on your review, or say if you are blocked." % (int(idle), login)
        action = "Review the PR."
    else:
        line = "No activity for about %d hours. @%s, please post a short status, or say if you are blocked." % (int(idle), login)
        action = "Post a status update."
    return "\n".join([MARK, line, "", "## Action Items", "- [ ] " + action])

# ---------- GitHub I/O ----------
def gh(args, check=True):
    r = subprocess.run(["gh"] + args, capture_output=True, text=True)
    if check and r.returncode != 0: raise RuntimeError("gh %s failed: %s" % (" ".join(args[:3]), (r.stderr or r.stdout).strip()[:300]))
    return r.stdout

def api_list(path):
    out, dec, i = [], json.JSONDecoder(), 0
    text = gh(["api", path, "--paginate"]).strip()
    while i < len(text):
        obj, j = dec.raw_decode(text, i); i = j
        while i < len(text) and text[i].isspace(): i += 1
        out += obj if isinstance(obj, list) else [obj]
    return out

def main():
    dry = "--dry-run" in sys.argv
    repo = os.environ["REPO"]
    cfg = {"bot": os.environ.get("BOT_LOGIN", "admiral-worlock[bot]"), "instinct": os.environ.get("INSTINCT_LOGIN", ""), "muse": os.environ.get("MUSE_LOGIN", ""),
           "idle": float(os.environ.get("IDLE_HOURS", "3")), "muse_extra": float(os.environ.get("MUSE_EXTRA_HOURS", "2")),
           "cooldown": float(os.environ.get("COOLDOWN_HOURS", "24")), "max": int(os.environ.get("MAX_NUDGES", "5")),
           "no_branch_idle": float(os.environ.get("NO_BRANCH_IDLE_HOURS", "24")), "no_branch_max": int(os.environ.get("NO_BRANCH_MAX", "5"))}
    if not cfg["instinct"] or not cfg["muse"]:
        print("INSTINCT_LOGIN and MUSE_LOGIN must both be set. Nothing to do."); return
    now = dt.datetime.now(dt.timezone.utc)
    items = []
    branches = {int(m.group(1)) for b in api_list("repos/%s/branches?per_page=100" % repo) if (m := BRANCH.match(b["name"]))}
    for i in api_list("repos/%s/issues?state=open&per_page=100" % repo):
        if "pull_request" not in i and i.get("assignees"): items.append(dict(i, is_pr=False, has_branch=i["number"] in branches))
    for p in api_list("repos/%s/pulls?state=open&per_page=100" % repo):
        if p["head"]["repo"] and p["head"]["repo"]["full_name"] == repo: items.append(dict(p, is_pr=True))
    sent = no_branch_sent = 0
    for item in items:
        if sent >= cfg["max"]: break
        n = item["number"]
        try:
            comments = api_list("repos/%s/issues/%d/comments?per_page=100" % (repo, n))
            reviews, commits = [], []
            if item["is_pr"]:
                reviews = api_list("repos/%s/pulls/%d/reviews?per_page=100" % (repo, n))
                commits = [c["commit"]["committer"]["date"] for c in api_list("repos/%s/pulls/%d/commits?per_page=100" % (repo, n))]
            branchless = not item["is_pr"] and not item["has_branch"]
            if branchless and no_branch_sent >= cfg["no_branch_max"]: continue
            if branchless and waiting_on_boss(item, comments): continue
            act = last_activity(item["created_at"], comments, reviews, commits, cfg["bot"])
            res = decide_nudge(item, now, act, last_nudge(comments, cfg["bot"]), cfg)
            if not res: continue
            login, idle = res
            reviewer = item["is_pr"] and any(r["login"] == login for r in item.get("requested_reviewers", []))
            body = nudge_text(login, idle, cfg, branchless, reviewer=reviewer)
            print("#%d: nudging @%s (idle %.1f h)" % (n, login, idle))
            if not dry:
                gh(["api", "-X", "POST", "repos/%s/issues/%d/comments" % (repo, n), "-f", "body=" + body])
            sent += 1
            if branchless: no_branch_sent += 1
        except Exception as e:
            print("#%d: error: %s" % (n, e))
    print("done, %d nudge(s)%s" % (sent, " (dry run)" if dry else ""))

def run():
    return main()


if __name__ == "__main__":
    run()

