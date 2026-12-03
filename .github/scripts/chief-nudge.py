#!/usr/bin/env python3
"""Admiral Worlock nudge: reminds an agent about stuck work. NO AI, and the cooldown is checked in code.

An item is "stuck" when it is in flight and has had no activity from anyone except Admiral Worlock itself
for a number of hours. In flight means: an open issue labeled status:in-progress, or an open PR.
Who gets nudged: the agent named by the issue's agent: label; for a PR, the agent(s) whose review is requested,
or else the PR's author if that is an agent. Muse gets extra time (it only checks mentions about once an hour
and each of its actions waits for the owner to approve).
A nudge is a plain reminder. It is NOT an order, and it never pre-approves anything.
At most one nudge per item per COOLDOWN_HOURS, decided by comparing timestamps of our own earlier nudges.

Environment: GH_TOKEN, REPO, BOT_LOGIN, INSTINCT_LOGIN, MUSE_LOGIN, optional IDLE_HOURS (3),
MUSE_EXTRA_HOURS (2), COOLDOWN_HOURS (24), MAX_NUDGES (5). Flag: --dry-run
"""
import datetime as dt, json, os, subprocess, sys

MARK = "<!-- admiral-worlock-nudge -->"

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
    if "status:in-progress" not in labels: return []
    for lab, key in (("agent:mindfazer", cfg["instinct"]), ("agent:vetch", cfg["muse"])):
        if lab in labels: return [key]
    return []

def decide_nudge(item, now, last_act, last_nudge_ts, cfg):
    """Returns (login, idle_hours) to nudge, or None."""
    targets = targets_for(item, cfg)
    if not targets: return None
    if last_nudge_ts is not None and hours_between(now, last_nudge_ts) < cfg["cooldown"]: return None
    idle = hours_between(now, last_act)
    for login in targets:
        need = cfg["idle"] + (cfg["muse_extra"] if login == cfg["muse"] else 0)
        if idle >= need: return login, idle
    return None

def nudge_text(login, idle, cfg):
    return "\n".join([MARK, "Status check: nothing has happened on this for about %d hours." % int(idle),
                      "@%s, please post a short status update, or say if you are blocked." % login, "",
                      "<sub>This is a reminder, not an instruction. Admiral Worlock sends at most one reminder per item every %d hours.</sub>" % cfg["cooldown"]])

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
           "cooldown": float(os.environ.get("COOLDOWN_HOURS", "24")), "max": int(os.environ.get("MAX_NUDGES", "5"))}
    if not cfg["instinct"] or not cfg["muse"]:
        print("INSTINCT_LOGIN and MUSE_LOGIN must both be set. Nothing to do."); return
    now = dt.datetime.now(dt.timezone.utc)
    items = []
    for i in api_list("repos/%s/issues?state=open&labels=status:in-progress&per_page=100" % repo):
        if "pull_request" not in i: items.append(dict(i, is_pr=False))
    for p in api_list("repos/%s/pulls?state=open&per_page=100" % repo):
        if p["head"]["repo"] and p["head"]["repo"]["full_name"] == repo: items.append(dict(p, is_pr=True))
    sent = 0
    for item in items:
        if sent >= cfg["max"]: break
        n = item["number"]
        try:
            comments = api_list("repos/%s/issues/%d/comments?per_page=100" % (repo, n))
            reviews, commits = [], []
            if item["is_pr"]:
                reviews = api_list("repos/%s/pulls/%d/reviews?per_page=100" % (repo, n))
                commits = [c["commit"]["committer"]["date"] for c in api_list("repos/%s/pulls/%d/commits?per_page=100" % (repo, n))]
            act = last_activity(item["created_at"], comments, reviews, commits, cfg["bot"])
            res = decide_nudge(item, now, act, last_nudge(comments, cfg["bot"]), cfg)
            if not res: continue
            login, idle = res
            body = nudge_text(login, idle, cfg)
            print("#%d: nudging @%s (idle %.1f h)" % (n, login, idle))
            if not dry:
                gh(["api", "-X", "POST", "repos/%s/issues/%d/comments" % (repo, n), "-f", "body=" + body])
            sent += 1
        except Exception as e:
            print("#%d: error: %s" % (n, e))
    print("done, %d nudge(s)%s" % (sent, " (dry run)" if dry else ""))

if __name__ == "__main__":
    main()

