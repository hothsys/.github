"""Detect stale Dependabot PRs in Admiral; issue commands only as mindfazer."""

import argparse
import io
import json
import os
import re
import subprocess
import zipfile
from base64 import b64decode
from datetime import datetime, timedelta, timezone
from pathlib import Path

from digest import pr_hold

PILOT = frozenset({"hothsys/.github", "hothsys/delta"})
STATE_REPO = "hothsys/.github"
REF = "heads/automation/dependabot-freshness-state"
ACTOR = "mindfazer"
ACTOR_ID = 358955631
ADMIRAL = "admiral-worlock[bot]"
ADMIRAL_ID = 361808494
BOT = "dependabot[bot]"
BOT_ID = 49699333
ARTIFACT = "chief-dependabot-freshness"
SHA = re.compile(r"[0-9a-f]{40}")
WAIT = timedelta(hours=2)
MAX_RECEIPT = 65536
MAX_STATE = 2 * 1024 * 1024


def now():
    return datetime.now(timezone.utc)  # noqa: UP017 - support Python 3.10


def ts(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def stamp(value):
    return value.isoformat(timespec="seconds")


def sha(value):
    return isinstance(value, str) and SHA.fullmatch(value) is not None


def identity(user, name, ident=None):
    return (
        isinstance(user, dict)
        and user.get("login") == name
        and (ident is None or user.get("id") == ident)
    )


class APIError(RuntimeError):
    def __init__(self, code):
        super().__init__(f"GitHub request did not confirm ({code})")
        self.code = code


def gh(path, method="GET", data=None, *, paginate=False, binary=False):
    args = ["gh", "api", "-X", method, path]
    if paginate:
        args.extend(["--paginate", "--slurp"])
    if data is not None:
        args.extend(["--input", "-"])
    result = subprocess.run(
        args,
        input=json.dumps(data).encode() if data is not None else None,
        capture_output=True,
        timeout=30,
        check=False,
    )
    if result.returncode:
        match = re.search(rb"\(HTTP (\d{3})\)", result.stderr)
        raise APIError(int(match[1]) if match else None)
    return result.stdout if binary else json.loads(result.stdout)


def list_all(api, path):
    sep = "&" if "?" in path else "?"
    pages = api(f"{path}{sep}per_page=100", paginate=True)
    if not pages or not all(isinstance(page, list) for page in pages):
        raise ValueError("unverified collection")
    rows = [item for page in pages for item in page]
    ids = [item["id"] for item in rows]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate collection items")
    return rows


def repo_ok(meta, repo):
    return (
        repo in PILOT
        and meta.get("full_name") == repo
        and meta.get("visibility") == "public"
        and meta.get("private") is False
        and meta.get("archived") is False
        and meta.get("disabled") is False
    )


def candidate(api, repo, number):
    """Return an exact stale state, or no action on any unsafe or current PR."""
    root = f"repos/{repo}"
    meta = api(root)
    if not repo_ok(meta, repo):
        return None
    pr = api(f"{root}/pulls/{number}")
    head, base = pr.get("head") or {}, pr.get("base") or {}
    if (
        pr.get("state") != "open"
        or pr.get("draft") is not False
        or pr.get("locked") is not False
        or pr.get("number") != number
        or not identity(pr.get("user"), BOT, BOT_ID)
        or (head.get("repo") or {}).get("full_name") != repo
        or (base.get("repo") or {}).get("full_name") != repo
        or base.get("ref") != meta.get("default_branch")
        or pr.get("mergeable") is not True
        or pr.get("mergeable_state") not in {"behind", "blocked", "clean", "unstable"}
        or not isinstance(base.get("ref"), str)
        or not sha(head.get("sha"))
    ):
        return None
    # The PR's embedded base can lag. Resolve current base independently and
    # bind compare to both SHAs so we never mistake a stale response for evidence.
    branch = api(f"{root}/branches/{base['ref']}")
    live_base = branch.get("commit", {}).get("sha")
    if not sha(live_base) or live_base == head["sha"]:
        return None
    cmp = api(f"{root}/compare/{live_base}...{head['sha']}")
    behind = cmp.get("behind_by")
    if cmp.get("base_commit", {}).get("sha") != live_base or type(behind) is not int or behind < 1:
        return None
    reviews = list_all(api, f"{root}/pulls/{number}/reviews")
    if pr_hold(pr, reviews):
        return None
    graph = """query($owner:String!,$repo:String!,$n:Int!){repository(owner:$owner,name:$repo){pullRequest(number:$n){headRefOid reviewThreads(first:100){pageInfo{hasNextPage} nodes{isResolved}}}}}"""
    data = api(
        "graphql",
        "POST",
        {
            "query": graph,
            "variables": {
                "owner": "hothsys",
                "repo": repo.split("/")[1],
                "n": number,
            },
        },
    )
    review = data.get("data", {}).get("repository", {}).get("pullRequest") or {}
    threads = review.get("reviewThreads") or {}
    if (
        data.get("errors")
        or review.get("headRefOid") != head["sha"]
        or threads.get("pageInfo", {}).get("hasNextPage") is not False
        or not isinstance(threads.get("nodes"), list)
        or any(row.get("isResolved") is not True for row in threads["nodes"])
    ):
        return None
    return {"repo": repo, "pr": number, "head": head["sha"], "base": live_base}


def detect(api, repo):
    if repo not in PILOT or not repo_ok(api(f"repos/{repo}"), repo):
        return []
    rows = list_all(api, f"repos/{repo}/pulls?state=open")
    found = []
    for pr in rows:
        if identity(pr.get("user"), BOT, BOT_ID) and type(pr.get("number")) is int:
            value = candidate(api, repo, pr["number"])
            if value:
                found.append(value)
    return found


def key(value):
    if (
        not isinstance(value, dict)
        or value.get("repo") not in PILOT
        or type(value.get("pr")) is not int
        or value["pr"] <= 0
        or not sha(value.get("head"))
        or not sha(value.get("base"))
    ):
        raise ValueError("invalid stale state")
    return ":".join((value["repo"], str(value["pr"]), value["head"], value["base"]))


def receipt(api, repo, deployed, clock):
    """Return the latest verified candidate list, or None without a fresh receipt."""
    root = f"repos/{repo}"
    runs = api(
        f"{root}/actions/workflows/chief-sweep.yml/runs?event=workflow_dispatch"
        "&branch=main&status=completed&per_page=1"
    )["workflow_runs"]
    if not runs:
        return None
    run = runs[0]
    expected = "hothsys/.github/.github/workflows/reusable-chief-sweep.yml@v3"
    age = clock - ts(run["created_at"])
    if (
        run.get("event") != "workflow_dispatch"
        or run.get("head_branch") != "main"
        or run.get("status") != "completed"
        or (run.get("head_repository") or {}).get("full_name") != repo
        or not identity(run.get("actor"), ADMIRAL, ADMIRAL_ID)
        or run.get("run_attempt") != 1
        or not timedelta(0) <= age <= WAIT
        or not any(
            item.get("path") == expected and item.get("sha") == deployed
            for item in run.get("referenced_workflows", [])
        )
    ):
        return None
    artifacts = api(f"{root}/actions/runs/{run['id']}/artifacts?name={ARTIFACT}&per_page=10")
    items = artifacts.get("artifacts", [])
    if len(items) != 1 or artifacts.get("total_count") != 1:
        return None
    a = items[0]
    if (
        a.get("name") != ARTIFACT
        or a.get("expired") is not False
        or not 0 < a.get("size_in_bytes", 0) <= MAX_RECEIPT
        or a.get("workflow_run", {}).get("id") != run["id"]
    ):
        return None
    blob = api(f"{root}/actions/artifacts/{a['id']}/zip", binary=True)
    if len(blob) > MAX_RECEIPT:
        raise ValueError("oversized receipt")
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        entries = archive.infolist()
        if (
            len(entries) != 1
            or entries[0].filename != "candidates.json"
            or entries[0].file_size > MAX_RECEIPT
        ):
            raise ValueError("unexpected receipt archive")
        found = json.loads(archive.read(entries[0]))
    if (
        not isinstance(found, list)
        or len(found) > 100
        or len({key(item) for item in found}) != len(found)
    ):
        raise ValueError("invalid receipt collection")
    if any(item["repo"] != repo for item in found):
        raise ValueError("receipt repository mismatch")
    return found


class Ledger:
    """One repository state ref. Non-force sibling updates cannot both win."""

    def __init__(self, api):
        self.api = api
        self.root = f"repos/{STATE_REPO}/git"

    def read(self):
        try:
            ref = self.api(f"{self.root}/ref/{REF}")
        except APIError as err:
            if err.code == 404:
                return None, {}
            raise
        parent = ref["object"]["sha"]
        head = self.api(f"{self.root}/commits/{parent}")
        tree = self.api(f"{self.root}/trees/{head['tree']['sha']}")
        entries = tree.get("tree", [])
        if (
            tree.get("truncated") is not False
            or len(entries) != 1
            or entries[0].get("path") != "ledger.json"
            or entries[0].get("type") != "blob"
            or not 0 < entries[0].get("size", 0) <= MAX_STATE
        ):
            raise ValueError("unexpected state tree")
        item = self.api(f"{self.root}/blobs/{entries[0]['sha']}")
        stored = json.loads(b64decode(item["content"]))
        if stored.get("version") != 1 or not isinstance(stored.get("entries"), dict):
            raise ValueError("unknown state format")
        return parent, stored["entries"]

    def save(self, parent, entries):
        body = json.dumps({"version": 1, "entries": entries}, sort_keys=True, separators=(",", ":"))
        if len(body.encode()) > MAX_STATE:
            raise ValueError("state size limit reached")
        b = self.api(f"{self.root}/blobs", "POST", {"content": body, "encoding": "utf-8"})
        t = self.api(
            f"{self.root}/trees",
            "POST",
            {
                "tree": [
                    {"path": "ledger.json", "mode": "100644", "type": "blob", "sha": b["sha"]},
                ]
            },
        )
        commit = self.api(
            f"{self.root}/commits",
            "POST",
            {
                "message": "record dependabot freshness state",
                "tree": t["sha"],
                "parents": [parent] if parent else [],
            },
        )
        try:
            if parent:
                result = self.api(
                    f"{self.root}/refs/{REF}", "PATCH", {"sha": commit["sha"], "force": False}
                )
            else:
                result = self.api(
                    f"{self.root}/refs", "POST", {"ref": f"refs/{REF}", "sha": commit["sha"]}
                )
        except APIError as err:
            if err.code in {409, 422} and self.read()[0] != parent:
                return False
            raise
        return result.get("object", {}).get("sha") == commit["sha"]


def only_bot_commits(api, state):
    root = f"repos/{state['repo']}"
    pr = api(f"{root}/pulls/{state['pr']}")
    commits = list_all(api, f"{root}/pulls/{state['pr']}/commits")
    return (
        pr.get("head", {}).get("sha") == state["head"]
        and commits
        and len(commits) == pr.get("commits")
        and commits[-1].get("sha") == state["head"]
        and all(
            identity(c.get("author"), BOT, BOT_ID)
            and c["author"].get("type") == "Bot"
            and c.get("commit", {}).get("verification", {}).get("verified") is True
            for c in commits
        )
    )


def comments(api, state):
    return list_all(api, f"repos/{state['repo']}/issues/{state['pr']}/comments")


def seen_command(rows, name, since):
    return next(
        (
            row
            for row in reversed(rows)
            if (row.get("body") or "").strip() == f"@dependabot {name}"
            and ts(row["created_at"]) >= since
        ),
        None,
    )


def acknowledged(api, state, message, rows):
    if any(
        identity(c.get("user"), BOT, BOT_ID) and ts(c["created_at"]) >= ts(message["created_at"])
        for c in rows
    ):
        return True
    rx = list_all(api, f"repos/{state['repo']}/issues/comments/{message['id']}/reactions")
    return any(identity(r.get("user"), BOT, BOT_ID) for r in rx)


def store(ledger, parent, entries, name, row, phase, clock, **extra):
    newer = {**row, **extra, "phase": phase, "at": stamp(clock)}
    if ledger.save(parent, {**entries, name: newer}):
        return newer
    return None


def process(api, ledger, state, clock, notice):
    name = key(state)
    parent, entries = ledger.read()
    row = entries.get(name)
    if row and row.get("phase") in {"done", "escalated"}:
        return
    live = candidate(api, state["repo"], state["pr"])
    if live != state:
        if row:
            store(ledger, parent, entries, name, row, "done", clock)
        return
    rows = comments(api, state)
    if not row:
        if any(
            k.startswith(f"{state['repo']}:{state['pr']}:")
            and (clock - ts(old["started"]) < WAIT or old.get("phase") in {"rebase", "recreate"})
            for k, old in entries.items()
        ):
            return
        if any(seen_command(rows, action, clock - WAIT) for action in ("rebase", "recreate")):
            return
        row = store(
            ledger,
            parent,
            entries,
            name,
            {"state": state, "started": stamp(clock)},
            "rebase",
            clock,
        )
        if not row:
            return
        send_checked(api, state, "rebase", clock)
        return

    phase = row["phase"]
    placed = ts(row["at"])
    message = seen_command(rows, phase, placed)
    if message and acknowledged(api, state, message, rows):
        store(ledger, parent, entries, name, row, "done", clock)
        return
    if clock - placed < WAIT:
        return
    if (
        phase == "rebase"
        and message
        and identity(message.get("user"), ACTOR, ACTOR_ID)
        and only_bot_commits(api, state)
    ):
        if seen_command(rows, "recreate", ts(row["started"])):
            store(ledger, parent, entries, name, row, "done", clock)
            return
        row = store(ledger, parent, entries, name, row, "recreate", clock)
        if row:
            send_checked(api, state, "recreate", clock, rebase=message)
        return
    reason = (
        "recreate not safe or command not confirmed"
        if phase == "rebase"
        else "no response to recreate"
    )
    escalation = store(ledger, parent, entries, name, row, "escalated", clock, reason=reason)
    if escalation:
        notice(state, reason)


def send_checked(api, state, action, clock, *, rebase=None):
    live = candidate(api, state["repo"], state["pr"])
    if live != state:
        return
    recent = comments(api, state)
    cutoff = ts(rebase["created_at"]) if rebase else clock - WAIT
    if seen_command(recent, action, cutoff):
        return
    if action == "recreate" and (
        rebase is None
        or acknowledged(api, state, rebase, recent)
        or not only_bot_commits(api, state)
    ):
        return
    # Read the full stale/hold evidence again at the posting boundary after any
    # branch provenance or acknowledgment checks.
    if candidate(api, state["repo"], state["pr"]) != state:
        return
    result = api(
        f"repos/{state['repo']}/issues/{state['pr']}/comments",
        "POST",
        {"body": f"@dependabot {action}"},
    )
    if (
        not identity(result.get("user"), ACTOR, ACTOR_ID)
        or result.get("body") != f"@dependabot {action}"
        or type(result.get("id")) is not int
    ):
        raise ValueError("comment receipt not verified")
    found = api(f"repos/{state['repo']}/issues/comments/{result['id']}")
    if (
        not identity(found.get("user"), ACTOR, ACTOR_ID)
        or found.get("body") != result["body"]
        or found.get("html_url") != result.get("html_url")
    ):
        raise ValueError("comment readback did not match")
    print(f"{action} posted on {state['repo']}#{state['pr']}: {found['html_url']}")


def execute(api, clock):
    if not identity(api("user"), ACTOR, ACTOR_ID):
        raise ValueError("command executor must authenticate as mindfazer")
    deployed = api(f"repos/{STATE_REPO}/git/ref/tags/v3")["object"]["sha"]
    if not sha(deployed):
        raise ValueError("active revision unverified")
    ledger = Ledger(api)
    _, entries = ledger.read()
    pending = {
        name: row["state"]
        for name, row in entries.items()
        if row.get("phase") in {"rebase", "recreate"}
    }
    confirmed = set()
    for repo in sorted(PILOT):
        candidates = receipt(api, repo, deployed, clock)
        if candidates is None:
            continue
        confirmed.add(repo)
        for state in candidates:
            pending.setdefault(key(state), state)
    for state in pending.values():
        if state["repo"] not in confirmed:
            continue
        process(
            api,
            ledger,
            state,
            clock,
            lambda s, reason: print(
                f"ESCALATE {s['repo']}#{s['pr']}: {reason} ({s['head'][:7]} on {s['base'][:7]})",
                flush=True,
            ),
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    detect_cmd = sub.add_parser("detect")
    detect_cmd.add_argument("--out", required=True, type=Path)
    sub.add_parser("execute")
    args = parser.parse_args()
    if args.mode == "detect":
        args.out.write_text(
            json.dumps(detect(gh, os.environ["GITHUB_REPOSITORY"])), encoding="utf-8"
        )
    else:
        execute(gh, now())


if __name__ == "__main__":
    main()
