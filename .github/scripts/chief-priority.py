#!/usr/bin/env python3
"""Admiral Worlock priority writer. NO AI. Sets the Priority field on the HothSys
Operations board, but only when the field is empty: a value the Boss set always
wins, and a value Admiral already set is never rewritten by a later pass (#403).

Modes:
  chief-priority.py --repo owner/name --issue N --priority high|normal|low
      Set Priority for one issue when empty. Used by chief-triage-apply.sh.
  chief-priority.py --repo owner/name --auto-low
      Sweep mode: every open issue in the repo older than 7 days whose latest
      non-empty Action Items block asks for nothing but a priority call (or
      names no open Boss item at all) gets Priority low when the field is
      empty. Issues filed in the last 7 days are skipped, so the auto-low
      never preempts a pending priority call.

Environment: GH_TOKEN (App token, Organization Projects: read and write),
ORG (hothsys), PROJECT_NUMBER (2). Flag: --dry-run
"""

import argparse
import datetime
import json
import os
import re
import subprocess
import sys


def gql(query, **v):
    cmd = ["gh", "api", "graphql", "-f", "query=" + query]
    for k, val in v.items():
        cmd += ["-F" if isinstance(val, int) else "-f", f"{k}={val}"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[:400])
    out = json.loads(r.stdout)
    if out.get("errors"):
        raise RuntimeError(json.dumps(out["errors"])[:400])
    return out["data"]


PROJ = """query($org:String!,$n:Int!){organization(login:$org){projectV2(number:$n){id
 priority:field(name:"Priority"){... on ProjectV2SingleSelectField{id options{id name}}}
 status:field(name:"Status"){... on ProjectV2SingleSelectField{id}}}}}"""
ISSUE = """query($org:String!,$name:String!,$n:Int!){repository(owner:$org,name:$name){
 issue(number:$n){id number state createdAt body comments(last:20){nodes{body}}}}}"""
ITEM = """query($p:ID!,$c:ID!){node(id:$p){... on ProjectV2{id}}
 projectItems:node(id:$c){__typename ... on Issue{id}}}"""
ITEMS = """query($p:ID!,$after:String){node(id:$p){... on ProjectV2{items(first:100,after:$after){
 pageInfo{hasNextPage endCursor} nodes{id content{__typename ... on Issue{id}}
 priority:fieldValueByName(name:"Priority"){... on ProjectV2ItemFieldSingleSelectValue{name}}}}}}}"""
ADD = (
    """mutation($p:ID!,$c:ID!){addProjectV2ItemById(input:{projectId:$p,contentId:$c}){item{id}}}"""
)
SET = """mutation($p:ID!,$i:ID!,$f:ID!,$o:String!){updateProjectV2ItemFieldValue(input:{projectId:$p,itemId:$i,
 fieldId:$f,value:{singleSelectOptionId:$o}}){projectV2Item{id}}}"""

NUDGE_MARK = "admiral-worlock-nudge"
PRIORITY_ONLY_RE = re.compile(
    r"(?i)^[\s\-*\[\]x]*(?:the\s+)?boss?\b[^:]*:\s*(?:set\s+(?:the\s+)?priority|(?:the\s+)?priority(?:\s+call)?)\W*$"
    r"|^[\s\-*\[\]x]*@hgosalia\s*:\s*(?:set\s+(?:the\s+)?priority|(?:the\s+)?priority(?:\s+call)?)\W*$"
)


def action_block(body):
    if not body:
        return None
    idx = body.lower().rfind("action item")
    if idx < 0:
        return None
    return "\n".join(body[idx:].splitlines()[1:]).strip()


def open_boss_items(bodies):
    """Open unchecked lines naming the Boss in the latest non-empty Action Items block."""
    for body in reversed(bodies):
        if not body or NUDGE_MARK in body:
            continue
        block = action_block(body)
        if not block:
            continue
        return [
            ln.strip()
            for ln in block.splitlines()
            if ("boss" in ln.lower() or "@hgosalia" in ln.lower()) and "[x]" not in ln.lower()
        ]
    return []


# The triage vocabulary is lowercase high/normal/low; the board spells its own
# options (Urgent/High/Medium/Low today) and "normal" has no exact counterpart.
ALIASES = {"normal": "medium"}


def resolve_option(opts, value):
    """Board (display name, id) for a triage-vocabulary value, or None."""
    name = ALIASES.get(value.lower(), value.lower())
    return opts.get(name)


def project_meta(org, num):
    p = gql(PROJ, org=org, n=num)["organization"]["projectV2"]
    if not p.get("priority"):
        sys.exit("::error::no Priority field on the board")
    return p["id"], p["priority"]["id"], {
        o["name"].lower(): (o["name"], o["id"]) for o in p["priority"]["options"]
    }


def card_map(pid):
    """content id -> (item id, current priority name or None)"""
    out, after = {}, None
    while True:
        d = gql(ITEMS, p=pid, **({"after": after} if after else {}))["node"]["items"]
        for it in d["nodes"]:
            c = it.get("content") or {}
            if c.get("__typename") == "Issue" and c.get("id"):
                out[c["id"]] = (it["id"], (it["priority"] or {}).get("name"))
        if not d["pageInfo"]["hasNextPage"]:
            return out
        after = d["pageInfo"]["endCursor"]


def set_if_empty(pid, fid, opts, cards, cid, label, value, dry):
    opt = resolve_option(opts, value)
    if opt is None:
        print(f"::warning::priority value {value!r} not on the board, skipped {label}")
        return False
    board_name, oid = opt
    if cid in cards:
        item, cur = cards[cid]
        if cur:
            print(f"keep {label}: Priority already {cur}")
            return False
    else:
        if dry:
            print(f"would add card and set {label}: Priority {board_name}")
            return True
        item = gql(ADD, p=pid, c=cid)["addProjectV2ItemById"]["item"]["id"]
    print(f"set {label}: Priority {board_name}" + (" (dry run)" if dry else ""))
    if not dry:
        gql(SET, p=pid, i=item, f=fid, o=oid)
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--issue", type=int)
    ap.add_argument("--priority", choices=["high", "normal", "low"])
    ap.add_argument("--auto-low", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    org, repo = a.repo.split("/", 1)
    porg = os.environ.get("ORG", org)
    pid, fid, opts = project_meta(porg, int(os.environ.get("PROJECT_NUMBER", "2")))
    cards = card_map(pid)
    if a.issue and a.priority:
        d = gql(ISSUE, org=org, name=repo, n=a.issue)["repository"]["issue"]
        if d and d["state"] == "OPEN":
            set_if_empty(
                pid, fid, opts, cards, d["id"], f"{a.repo}#{a.issue}", a.priority, a.dry_run
            )
        return
    if a.auto_low:
        cutoff = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=7)
        q = """query($org:String!,$name:String!){repository(owner:$org,name:$name){
 issues(states:OPEN,first:100){nodes{id number createdAt body comments(last:20){nodes{body}} labels(first:30){nodes{name}}}}}}"""
        issues = gql(q, org=org, name=repo)["repository"]["issues"]["nodes"]
        for i in issues:
            if "digest" in {lbl["name"] for lbl in i["labels"]["nodes"]}:
                continue
            created = datetime.datetime.fromisoformat(i["createdAt"].replace("Z", "+00:00"))
            if created > cutoff:
                print(
                    f"skip {a.repo}#{i['number']}: filed in the last 7 days, its priority call is still pending"
                )
                continue
            items = open_boss_items(
                [i.get("body")] + [c.get("body") for c in i["comments"]["nodes"]]
            )
            if items and not all(PRIORITY_ONLY_RE.match(ln) for ln in items):
                print(
                    f"skip {a.repo}#{i['number']}: an open Boss item is more than a priority call"
                )
                continue
            set_if_empty(
                pid, fid, opts, cards, i["id"], f"{a.repo}#{i['number']}", "low", a.dry_run
            )
        return
    ap.error("give --issue with --priority, or --auto-low")


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as e:
        print(f"::error::priority write failed: {e}")
        sys.exit(1)
