#!/usr/bin/env python3
"""Admiral Worlock digest: one repo's section of the daily Factory Digest. NO AI computes anything here.

Every number, title and bucket comes from the GitHub API. Closed items appear only under Merged.
Buckets: Merged (24h), Waiting on the Boss, Stuck (waiting on an agent, idle), In progress, Dependabot.
A one or two sentence summary is asked from a free OpenRouter model (PROSE_MODELS, ids ending in :free only, 25s per model, no tools);
the summary is dropped if it carries numbers or titles. The section posts without it when every model fails.
The section carries <!-- factory-digest:REPO --> and is upserted in place on the digest issue.

Environment: GH_TOKEN, REPO (owner/name), DIGEST_ISSUE_NUMBER, DIGEST_ISSUE_REPO (default hothsys/.github),
BOSS_LOGIN (hgosalia), optional IDLE_HOURS (24), OPENROUTER_API_KEY and PROSE_MODELS (comma separated). Flags: --dry-run (print, do not post), --data-only (write the
section to DATA_FILE, default /tmp/digest-data.md, and do not post).
"""
import datetime as dt, json, os, re, subprocess, sys, urllib.error, urllib.request

NOW = dt.datetime.now(dt.timezone.utc)

def ts(s):
    return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)

def api(path, method="GET", body=None):
    cmd = ["gh", "api", "-X", method, path, "--paginate"] if method == "GET" else ["gh", "api", "-X", method, path, "--input", "-"]
    out = subprocess.run(cmd, input=json.dumps(body) if body is not None else None, capture_output=True, text=True, check=True).stdout
    if method != "GET":
        return json.loads(out) if out.strip() else None
    # --paginate prints one JSON array per page
    items, dec, i = [], json.JSONDecoder(), 0
    out = out.strip()
    while i < len(out):
        v, j = dec.raw_decode(out, i)
        items += v if isinstance(v, list) else [v]
        i = j
        while i < len(out) and out[i].isspace():
            i += 1
    return items

def title(s):
    return " ".join(s.split())[:90]

def last_action_item_is_boss(body, boss):
    """True when the last Action Items block names the Boss (or his login) as the owner of an open item."""
    if not body:
        return False
    idx = body.lower().rfind("action item")
    if idx < 0:
        return False
    tail = body[idx:]
    return any(("the boss" in ln.lower() or "@" + boss.lower() in ln.lower()) and "[x]" not in ln.lower()
               for ln in tail.splitlines()[1:])

def compute(repo, boss, idle_h):
    since = NOW - dt.timedelta(hours=24)
    merged, waiting, stuck, active, dep_merged, dep_wait = [], [], [], [], [], []
    closed = api(f"repos/{repo}/pulls?state=closed&sort=updated&direction=desc&per_page=50")
    for p in closed:
        if p.get("merged_at") and ts(p["merged_at"]) >= since:
            (dep_merged if p["user"]["login"].startswith("dependabot") else merged).append(p)
    for p in api(f"repos/{repo}/pulls?state=open&per_page=100"):
        n = p["number"]
        reviews = api(f"repos/{repo}/pulls/{n}/reviews?per_page=100")
        decided = [r for r in reviews if r["state"] in ("APPROVED", "CHANGES_REQUESTED")]
        approved = bool(decided) and decided[-1]["state"] == "APPROVED"
        label = f"#{n} {title(p['title'])}"
        if p["user"]["login"].startswith("dependabot"):
            dep_wait.append(label)
        elif approved and not p.get("draft"):
            waiting.append(label + " (approved, needs your merge)")
        elif (NOW - ts(p["updated_at"])).total_seconds() / 3600 >= idle_h:
            stuck.append(label + f" (no activity for {int((NOW - ts(p['updated_at'])).total_seconds() // 3600)}h)")
        else:
            active.append(label)
    for i in api(f"repos/{repo}/issues?state=open&per_page=100"):
        if i.get("pull_request") or i["title"].endswith("Factory Digest"):
            continue
        n = i["number"]
        label = f"#{n} {title(i['title'])}"
        comments = api(f"repos/{repo}/issues/{n}/comments?per_page=100") if i["comments"] else []
        last_body = comments[-1]["body"] if comments else i.get("body")
        if last_action_item_is_boss(last_body, boss):
            waiting.append(label + " (his decision)")
        elif (NOW - ts(i["updated_at"])).total_seconds() / 3600 >= idle_h and i.get("assignees"):
            stuck.append(label + f" (no activity for {int((NOW - ts(i['updated_at'])).total_seconds() // 3600)}h)")
    return merged, waiting, stuck, active, dep_merged, dep_wait

def section(repo, data, prose, boss):
    merged, waiting, stuck, active, dep_merged, dep_wait = data
    name = repo.split("/")[-1]
    def line(head, items):
        return f"- {head}: " + ("; ".join(items) if items else "none")
    lines = [f"@{boss} <!-- factory-digest:{name} -->", f"**{name}** | {NOW.astimezone(dt.timezone(dt.timedelta(hours=-5))).date()}"]
    lines.append(line("Merged (24h)", [f"#{p['number']} {title(p['title'])}" for p in merged]))
    lines.append(line("Waiting on you", waiting))
    lines.append(line("Stuck (waiting on an agent)", stuck))
    if active:
        lines.append(line("In progress", active))
    lines.append(line("Dependabot", [f"merged {', '.join('#%d' % p['number'] for p in dep_merged) or 'none'}", f"waiting {', '.join(dep_wait) or 'none'}"]))
    if prose:
        lines += ["", prose]
    return "\n".join(lines)

def prose(text):
    """One or two sentences about the section, from the first free model that answers. Empty on any failure."""
    key = os.environ.get("OPENROUTER_API_KEY")
    models = [m.strip().removeprefix("openrouter/") for m in os.environ.get("PROSE_MODELS", "").split(",") if m.strip()]
    ask = ("Summarize this repository digest section for the Boss in one or two plain sentences. "
           "Use only facts in it. Do not write issue or PR numbers or titles. No markdown.\n\n" + text)
    for m in models:
        if not key or not m.endswith(":free"):
            continue
        req = urllib.request.Request("https://openrouter.ai/api/v1/chat/completions",
            data=json.dumps({"model": m, "max_tokens": 800, "messages": [{"role": "user", "content": ask}]}).encode(),
            headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                out = " ".join((json.load(r)["choices"][0]["message"].get("content") or "").split())
        except urllib.error.HTTPError as e:
            print(f"prose: {m} HTTP {e.code}: {e.read()[:160]!r}; trying the next model", file=sys.stderr)
            continue
        except Exception as e:
            print(f"prose: {m} failed ({type(e).__name__}: {e}); trying the next model", file=sys.stderr)
            continue
        if not out:
            print(f"prose: {m} returned no text (reasoning used the token budget?); trying the next model", file=sys.stderr)
            continue
        if re.search(r"#\d", out):
            print(f"prose: {m} answer dropped (names an issue or PR number): {out[:200]!r}", file=sys.stderr)
            continue
        # Keep the first two sentences; a model that rambles is trimmed, not discarded.
        return " ".join(re.split(r"(?<=[.!?])\s+", out)[:2])[:400]
    return ""

def upsert(body, name):
    issue_repo = os.environ.get("DIGEST_ISSUE_REPO", "hothsys/.github")
    num = os.environ["DIGEST_ISSUE_NUMBER"]
    marker = f"<!-- factory-digest:{name} -->"
    for c in api(f"repos/{issue_repo}/issues/{num}/comments?per_page=100"):
        if marker in c["body"]:
            api(f"repos/{issue_repo}/issues/comments/{c['id']}", "PATCH", {"body": body})
            return f"updated comment {c['id']}"
    c = api(f"repos/{issue_repo}/issues/{num}/comments", "POST", {"body": body})
    return f"created comment {c['id']}"

def main():
    repo, boss = os.environ["REPO"], os.environ.get("BOSS_LOGIN", "hgosalia")
    idle_h = float(os.environ.get("IDLE_HOURS", "24"))
    data = compute(repo, boss, idle_h)
    base = section(repo, data, "", boss)
    body = section(repo, data, prose(base), boss)
    if "--data-only" in sys.argv:
        open(os.environ.get("DATA_FILE", "/tmp/digest-data.md"), "w").write(body + "\n")
        return
    if "--dry-run" in sys.argv:
        print(body)
        return
    print(upsert(body, repo.split("/")[-1]))

if __name__ == "__main__":
    main()
