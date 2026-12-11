#!/usr/bin/env python3
"""Admiral Worlock priority writer. NO AI. Sets the built-in org issue field
Priority (#434), but only when the field is empty: a value the Boss set always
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

Environment: GH_TOKEN (App token, org Issue fields: read, repo Issues: write),
ORG (hothsys). Flag: --dry-run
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


FIELD = """query($org:String!){organization(login:$org){issueFields(first:50){nodes{
 __typename ... on IssueFieldSingleSelect{name id options{id name}}}}}}"""
ISSUE = """query($org:String!,$name:String!,$n:Int!){repository(owner:$org,name:$name){
 issue(number:$n){id number state createdAt body priority:issueFieldValues(first:25){nodes{
 __typename ... on IssueFieldSingleSelectValue{value field{__typename ... on IssueFieldSingleSelect{name}}}}}
 comments(last:20){nodes{body}}}}}"""
SET = """mutation($i:ID!,$f:ID!,$o:ID!){setIssueFieldValue(input:{issueId:$i,
 issueFields:[{fieldId:$f,singleSelectOptionId:$o}]}){issue{id}}}"""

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


# The triage vocabulary is lowercase high/normal/low; the field spells its own
# options (Urgent/High/Medium/Low today) and "normal" has no exact counterpart.
ALIASES = {"normal": "medium"}


def resolve_option(opts, value):
    """Field (display name, id) for a triage-vocabulary value, or None."""
    name = ALIASES.get(value.lower(), value.lower())
    return opts.get(name)


def field_meta(org):
    """(field id, {lowercase name: (display name, option id)}) for Priority."""
    nodes = gql(FIELD, org=org)["organization"]["issueFields"]["nodes"]
    for f in nodes:
        if f.get("name") == "Priority":
            return f["id"], {o["name"].lower(): (o["name"], o["id"]) for o in f["options"]}
    sys.exit("::error::no Priority org issue field")


def current_priority(issue):
    """The issue's current Priority display name, or None."""
    for v in (issue.get("priority") or {}).get("nodes") or []:
        f = v.get("field") or {}
        if f.get("name") == "Priority":
            return v.get("value")
    return None


def set_if_empty(fid, opts, cur, iid, label, value, dry):
    opt = resolve_option(opts, value)
    if opt is None:
        print(f"::warning::priority value {value!r} not on the field, skipped {label}")
        return False
    board_name, oid = opt
    if cur:
        print(f"keep {label}: Priority already {cur}")
        return False
    print(f"set {label}: Priority {board_name}" + (" (dry run)" if dry else ""))
    if not dry:
        gql(SET, i=iid, f=fid, o=oid)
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
    fid, opts = field_meta(porg)
    if a.issue and a.priority:
        d = gql(ISSUE, org=org, name=repo, n=a.issue)["repository"]["issue"]
        if d and d["state"] == "OPEN":
            set_if_empty(
                fid,
                opts,
                current_priority(d),
                d["id"],
                f"{a.repo}#{a.issue}",
                a.priority,
                a.dry_run,
            )
        return
    if a.auto_low:
        cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=7)  # noqa: UP017 (dt.UTC needs Python 3.11+; stay py310-compatible)
        q = """query($org:String!,$name:String!){repository(owner:$org,name:$name){
 issues(states:OPEN,first:100){nodes{id number createdAt body priority:issueFieldValues(first:25){nodes{
 __typename ... on IssueFieldSingleSelectValue{value field{__typename ... on IssueFieldSingleSelect{name}}}}}
 comments(last:20){nodes{body}} labels(first:30){nodes{name}}}}}}"""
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
                fid, opts, current_priority(i), i["id"], f"{a.repo}#{i['number']}", "low", a.dry_run
            )
        return
    ap.error("give --issue with --priority, or --auto-low")


def run():
    try:
        return main()
    except RuntimeError as e:
        print(f"::error::priority write failed: {e}")
        sys.exit(1)


if __name__ == "__main__":
    run()
