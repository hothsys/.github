"""Stage 4 retry controller. The current PR head and original GitHub run own the budget."""

import json
import os
import re
import subprocess
import sys
from base64 import b64decode
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from urllib.parse import quote

BOT = "admiral-worlock[bot]"
NO_RUNNER = "The job was not acquired by Runner of type hosted even after multiple attempts"
SHA = re.compile(r"[0-9a-f]{40}")
ID = re.compile(r"[1-9][0-9]{0,18}")
REPO = re.compile(r"hothsys/[a-zA-Z0-9._-]+")
WORKFLOW = re.compile(r"\.github/workflows/[A-Za-z0-9_.-]+\.ya?ml")
PRODUCTION = re.compile(
    r"release|deploy|publish|production|signing|admiral|(^|[ /_-])chief([ /_.-]|$)", re.I
)
HOLD = {"needs-human", "no-chief", "hold", "on-hold", "do-not-merge"}
COMMAND = re.compile(r"@admiral-worlock rerun(?: ([1-9][0-9]{0,18}) ([1-9][0-9]{0,18}))?")
MARK = re.compile(
    r"<!-- stage4-retry head=([0-9a-f]{40}) run=([1-9][0-9]{0,18}) "
    r"job=([0-9a-f]{64}) attempt=([1-9][0-9]{0,2}) "
    r"slot=(auto|one|two|stop) state=(reserved|accepted|exhausted) -->"
)
GREEN = {"success", "neutral", "skipped"}
FAILURE = {"failure", "timed_out", "startup_failure"}


def enabled(stage, allowlist, repo):
    repos = json.loads(allowlist or "[]")
    return (
        bool(re.fullmatch(r"[1-9][0-9]{0,2}", stage))
        and int(stage) >= 4
        and isinstance(repos, list)
        and all(isinstance(x, str) and REPO.fullmatch(x) for x in repos)
        and REPO.fullmatch(repo) is not None
        and repo in repos
    )


def agent_logins():
    """Use the same configured identities as the other factory workflows."""
    instinct = os.environ.get("INSTINCT_LOGIN", "").strip().casefold()
    muse = os.environ.get("MUSE_LOGIN", "").strip().casefold()
    return {login for login in (instinct, muse) if login}, muse


def numeric(value):
    return type(value) is int and ID.fullmatch(str(value)) is not None


def gh(*args):
    proc = subprocess.run(["gh", "api", *args], capture_output=True, text=True, timeout=25)
    if proc.returncode:
        raise RuntimeError("GitHub request failed")
    return proc.stdout


class GitHub:
    def __init__(self, repo):
        self.repo = repo
        self.root = f"repos/{repo}"
        self.agents, self.muse_login = agent_logins()

    def get(self, path):
        return json.loads(gh(f"{self.root}/{path}"))

    def rows(self, path, key=None):
        sep = "&" if "?" in path else "?"
        pages = json.loads(gh(f"{self.root}/{path}{sep}per_page=100", "--paginate", "--slurp"))
        rows = [row for page in pages for row in (page[key] if key else page)]
        if key and {page["total_count"] for page in pages} != {len(rows)}:
            raise ValueError("incomplete result")
        if all("id" in row for row in rows) and len(rows) != len({row["id"] for row in rows}):
            raise ValueError("duplicate result")
        return rows

    def comment(self, number, body):
        return json.loads(
            gh(f"{self.root}/issues/{number}/comments", "-X", "POST", "-f", f"body={body}")
        )

    def edit(self, ident, body):
        gh(f"{self.root}/issues/comments/{ident}", "-X", "PATCH", "-f", f"body={body}")

    def hold(self, number):
        gh(f"{self.root}/issues/{number}/labels", "-X", "POST", "-f", "labels[]=needs-human")

    def start(self, ident):
        response = gh("--include", f"{self.root}/actions/jobs/{ident}/rerun", "-X", "POST")
        if not re.match(r"HTTP/\S+ 201\b", response):
            raise RuntimeError(
                "Rerun not confirmed; inspect the original run, don't repeat blindly"
            )


def pr_ok(pr, repo):
    head, base = pr.get("head") or {}, pr.get("base") or {}
    brepo = base.get("repo") or {}
    return (
        pr.get("state") == "open"
        and pr.get("draft") is False
        and head.get("repo", {}).get("full_name") == repo
        and brepo.get("full_name") == repo
        and base.get("ref") == brepo.get("default_branch")
        and isinstance(head.get("ref"), str)
        and isinstance(head.get("sha"), str)
        and SHA.fullmatch(head["sha"]) is not None
        and isinstance(base.get("sha"), str)
        and SHA.fullmatch(base["sha"]) is not None
        and not ({label["name"].casefold() for label in pr["labels"]} & HOLD)
    )


def run_ok(run, pr, repo):
    path = run.get("path") or ""
    return (
        numeric(run.get("id"))
        and numeric(run.get("workflow_id"))
        and WORKFLOW.fullmatch(path)
        and not PRODUCTION.search(path.removeprefix(".github/workflows/"))
        and not PRODUCTION.search(run.get("name") or "")
        and isinstance(run.get("name"), str)
        and bool(run["name"].strip())
        and run.get("event") == "pull_request"
        and run.get("status") == "completed"
        and (run.get("repository") or {}).get("full_name") == repo
        and (run.get("head_repository") or {}).get("full_name") == repo
        and run.get("head_sha") == pr["head"]["sha"]
        and run.get("head_branch") == pr["head"]["ref"]
        and numeric(run.get("run_attempt"))
    )


def parse_yaml(source):
    # Standard Psych on the hosted runner; no expressions, classes or objects evaluated.
    proc = subprocess.run(
        [
            "ruby",
            "-rpsych",
            "-rjson",
            "-e",
            "puts JSON.generate(Psych.safe_load(STDIN.read, aliases: false))",
        ],
        input=source,
        capture_output=True,
        text=True,
        timeout=5,
    )
    if proc.returncode:
        return None
    return json.loads(proc.stdout)


def workflow_graph(api, pr, run):
    payloads = []
    for ref in (pr["base"]["sha"], pr["head"]["sha"]):
        f = api.get(f"contents/{run['path']}?ref={ref}")
        if f.get("type") != "file" or f.get("encoding") != "base64" or not 0 < f["size"] <= 65536:
            return None
        payloads.append(b64decode(f["content"]))
    if payloads[0] != payloads[1]:
        return None  # Do not authorize jobs from a modified workflow definition.
    data = parse_yaml(payloads[0].decode("utf-8"))
    return data if isinstance(data, dict) and isinstance(data.get("jobs"), dict) else None


def is_leaf(graph, name):
    if not graph or not isinstance(name, str) or not name or PRODUCTION.search(name):
        return False
    jobs = graph["jobs"]
    matches = []
    # Match the actual GitHub job name to one static job key or name. A matrix may
    # append values to the display name; expressions and ambiguous matches fail closed.
    for key, job in jobs.items():
        if not isinstance(job, dict):
            return False
        label = job.get("name", key)
        if not isinstance(label, str) or "${{" in label:
            continue
        matrix = isinstance(job.get("strategy"), dict) and job["strategy"].get("matrix") is not None
        if label == name or (matrix and re.fullmatch(re.escape(label) + r" \([^\r\n]+\)", name)):
            matches.append(key)
    if len(matches) != 1:
        return False
    key = matches[0]
    target = jobs[key]
    if PRODUCTION.search(key) or "environment" in target or "uses" in target:
        return False  # Reusable workflow descendants and protected deployments are not leaf jobs.
    perms = target.get("permissions", graph.get("permissions"))
    if (
        perms is not None
        and perms != "read-all"
        and (not isinstance(perms, dict) or any(v not in {"read", "none"} for v in perms.values()))
    ):
        return False
    if not isinstance(target.get("steps"), list) or not target["steps"]:
        return False
    if re.search(r"\bsecrets\s*[.\[]", json.dumps([target, graph.get("env")]), re.I):
        return False
    for step in target["steps"]:
        if not isinstance(step, dict):
            return False
        if any(PRODUCTION.search(str(step.get(k, ""))) for k in ("name", "uses")):
            return False
        if re.search(
            r"\b(?:gh\s+release|npm\s+publish|docker\s+push|kubectl\s+apply|terraform\s+apply)\b",
            str(step.get("run", "")),
            re.I,
        ):
            return False
    for job in jobs.values():
        needs = job.get("needs", [])
        needs = [needs] if isinstance(needs, str) else needs
        if not isinstance(needs, list) or any(
            not isinstance(item, str) or item not in jobs for item in needs
        ):
            return False
        if key in needs:
            return False  # GitHub reruns dependent jobs too.
    return True


def jobs_for(api, run):
    return api.rows(f"actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs", "jobs")


def bound_job(job, run):
    return (
        numeric(job.get("id"))
        and job.get("run_id") == run["id"]
        and job.get("run_attempt") == run["run_attempt"]
        and job.get("head_sha") == run["head_sha"]
        and job.get("status") == "completed"
        and isinstance(job.get("name"), str)
    )


def no_runner(api, run, job):
    if (
        job.get("conclusion") != "cancelled"
        or type(job.get("runner_id")) is not int
        or job["runner_id"] != 0
        or job.get("steps") != []
    ):
        return False
    link = job.get("check_run_url") or ""
    match = re.fullmatch(
        r"https://api\.github\.com/" + re.escape(api.root) + r"/check-runs/([1-9][0-9]{0,18})", link
    )
    if not match:
        return False
    path = f"check-runs/{match[1]}"
    check = api.get(path)
    if (
        (check.get("app") or {}).get("slug") != "github-actions"
        or check.get("head_sha") != run["head_sha"]
        or check.get("status") != "completed"
        or check.get("conclusion") != "cancelled"
        or check.get("details_url")
        != f"https://github.com/{api.repo}/actions/runs/{run['id']}/job/{job['id']}"
    ):
        return False
    failures = [
        a["message"].strip()
        for a in api.rows(path + "/annotations")
        if a["annotation_level"] == "failure"
    ]
    return failures == [NO_RUNNER]


def eligible(api, graph, run, job):
    return (
        bound_job(job, run)
        and is_leaf(graph, job["name"])
        and (job.get("conclusion") in FAILURE or no_runner(api, run, job))
    )


def job_key(job):
    return sha256(job["name"].encode()).hexdigest()


def ledger(api, number, head):
    out = {}
    for c in api.rows(f"issues/{number}/comments"):
        if (c.get("user") or {}).get("login") != BOT:
            continue
        m = MARK.fullmatch((c.get("body") or "").partition("\n")[0])
        if not m or m[1] != head:
            continue
        if m[5] in out or not numeric(c.get("id")):
            raise ValueError("duplicate or invalid retry receipt")
        out[m[5]] = (int(m[2]), m[3], int(m[4]), m[6], c["id"])
    return out


def receipt(api, run, job, slot, state, text, *, human=False):
    marker = (
        f"<!-- stage4-retry head={run['head_sha']} run={run['id']} job={job_key(job)} "
        f"attempt={run['run_attempt']} slot={slot} state={state} -->"
    )
    link = f"https://github.com/{api.repo}/actions/runs/{run['id']}/job/{job['id']}"
    action = "- [ ] @hgosalia: Check this job before another attempt." if human else "None"
    return f"{marker}\n{text} ([job]({link})).\n\n## Action Items\n{action}"


def requested(event, agents):
    issue, comment = event.get("issue") or {}, event.get("comment") or {}
    actor = ((event.get("sender") or {}).get("login") or "").casefold()
    match = COMMAND.fullmatch((comment.get("body") or "").strip())
    if (
        event.get("action") != "created"
        or not issue.get("pull_request")
        or not numeric(issue.get("number"))
        or actor not in agents
        or ((comment.get("user") or {}).get("login") or "").casefold() != actor
        or comment.get("author_association") not in {"OWNER", "MEMBER", "COLLABORATOR"}
        or not match
    ):
        return None
    return (
        issue["number"],
        int(match[1]) if match[1] else None,
        int(match[2]) if match[2] else None,
        actor,
    )


def pr_from_run(api, run):
    sha = run.get("head_sha")
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        return None
    refs = api.rows(f"commits/{sha}/pulls")
    numbers = [
        pr["number"]
        for pr in refs
        if numeric(pr.get("number")) and pr_ok(pr, api.repo) and run_ok(run, pr, api.repo)
    ]
    if len(numbers) != 1:
        return None
    return api.get(f"pulls/{numbers[0]}")


def same_target(record, run, job):
    return record[:2] == (run["id"], job_key(job))


def accepted_previous(record, run, job):
    return (
        record is not None
        and same_target(record, run, job)
        and record[3] == "accepted"
        and record[2] + 1 == run["run_attempt"]
        and (run.get("triggering_actor") or {}).get("login") == BOT
    )


def first_retry_done(api, history, run, job, pr, requester):
    actor = ((run.get("triggering_actor") or {}).get("login") or "").casefold()
    # The configured MUSE role has the read-only connector. Do not require a
    # dummy manual retry before it reports an eligible failure on its own PR.
    return (
        accepted_previous(history.get("auto"), run, job)
        or (run["run_attempt"] >= 2 and actor in api.agents)
        or (
            requester == api.muse_login
            and run["run_attempt"] == 1
            and ((pr.get("user") or {}).get("login") or "").casefold() == requester
            and not history
        )
    )


def choose_command(api, pr, rid, jid, requester, history):
    if {"one", "two", "stop"} & history.keys():
        return []
    if rid is None:
        runs = api.rows(
            f"actions/runs?event=pull_request&head_sha={pr['head']['sha']}", "workflow_runs"
        )
    else:
        runs = [api.get(f"actions/runs/{rid}")]
    hits = []
    for run in runs:
        if not run_ok(run, pr, api.repo) or (rid is not None and run["id"] != rid):
            continue
        graph = workflow_graph(api, pr, run)
        for job in jobs_for(api, run):
            if (
                (jid is None or job["id"] == jid)
                and eligible(api, graph, run, job)
                and first_retry_done(api, history, run, job, pr, requester)
            ):
                hits.append((run, job))
    return hits


def choose_event(api, pr, run, history):
    jobs = jobs_for(api, run)
    if not jobs or not all(bound_job(job, run) for job in jobs):
        return None
    graph = workflow_graph(api, pr, run)
    if (
        not history
        and run["run_attempt"] == 1
        and run.get("conclusion") in {"cancelled", "failure"}
    ):
        bad = [job for job in jobs if job.get("conclusion") not in GREEN]
        if len(bad) == 1 and is_leaf(graph, bad[0]["name"]) and no_runner(api, run, bad[0]):
            return "auto", bad[0]
    for before, after in (("two", "stop"), ("one", "two")):
        prior = history.get(before)
        if not prior or after in history:
            continue
        matches = [j for j in jobs if accepted_previous(prior, run, j)]
        if len(matches) != 1 or not is_leaf(graph, matches[0]["name"]):
            continue
        job = matches[0]
        if job.get("conclusion") in GREEN:
            return None
        if after == "stop":
            return after, job
        if eligible(api, graph, run, job):
            return after, job
    return None


def perform(api, pr, run, job, slot, dry):
    number = pr["number"]
    if dry:
        return f"would {slot} on PR {number}, run {run['id']}, job {job['id']}"
    fresh = api.get(f"pulls/{number}")
    latest = api.get(f"actions/runs/{run['id']}")
    if (
        not pr_ok(fresh, api.repo)
        or not run_ok(latest, fresh, api.repo)
        or fresh["base"]["sha"] != pr["base"]["sha"]
        or any(
            latest.get(k) != run.get(k)
            for k in ("id", "head_sha", "run_attempt", "status", "conclusion", "triggering_actor")
        )
        or job not in jobs_for(api, latest)
    ):
        return "stopped: evidence changed before the write"
    if slot == "stop":
        # Never tag an inapplicable head or mention anyone before we have a
        # durable terminal receipt. The existing Digest lists the PR normally.
        api.comment(
            number,
            receipt(
                api,
                run,
                job,
                slot,
                "exhausted",
                "CI is still red after two Admiral retries",
                human=True,
            ),
        )
        api.hold(number)
        return "exhausted: owner notified and PR held"
    reserved = api.comment(
        number, receipt(api, run, job, slot, "reserved", "Checking one CI retry")
    )
    # Reserve before calling GitHub. An ambiguous reply is never retried blind.
    # Recheck the current SHA and attempt again after that network write.
    last_pr, last_run = api.get(f"pulls/{number}"), api.get(f"actions/runs/{run['id']}")
    if (
        not pr_ok(last_pr, api.repo)
        or not run_ok(last_run, last_pr, api.repo)
        or last_run["head_sha"] != run["head_sha"]
        or last_run["run_attempt"] != run["run_attempt"]
        or last_pr["base"]["sha"] != pr["base"]["sha"]
    ):
        return "stopped: the current head or original attempt changed"
    api.start(job["id"])
    api.edit(reserved["id"], receipt(api, run, job, slot, "accepted", "Queued one CI retry"))
    return f"queued {slot} retry"


def handle(api, event, mode, dry=False):
    if mode == "comment":
        cmd = requested(event, api.agents)
        if not cmd:
            return "ignored: no verified command"
        number, rid, jid, actor = cmd
        pr = api.get(f"pulls/{number}")
        if pr.get("number") != number or not pr_ok(pr, api.repo):
            return "ignored: PR not safe or no longer open"
        history = ledger(api, number, pr["head"]["sha"])
        hits = choose_command(api, pr, rid, jid, actor, history)
        if len(hits) != 1:
            if len(hits) > 1 and not dry:
                args = ", ".join(f"`{r['id']} {j['id']}`" for r, j in hits[:5])
                # Code spans avoid retriggering the command and nothing asks the owner.
                api.comment(
                    number,
                    f"More than one CI job qualifies. Add the run and job IDs: {args}. No retry started.\n\n## Action Items\nNone",
                )
            return "no verified unique eligible target; use RUN_ID JOB_ID if there is more than one"
        return perform(api, pr, *hits[0], "one", dry)
    payload = event.get("workflow_run") or {}
    rid = payload.get("id")
    if event.get("action") != "completed" or not numeric(rid):
        return "ignored: no completed workflow run"
    run = api.get(f"actions/runs/{rid}")
    if any(run.get(k) != payload.get(k) for k in ("id", "head_sha", "run_attempt")):
        return "ignored: superseded run event"
    pr = pr_from_run(api, run)
    if not pr or not pr_ok(pr, api.repo) or not run_ok(run, pr, api.repo):
        return "ignored: exact live PR or run not verified"
    history = ledger(api, pr["number"], run["head_sha"])
    selected = choose_event(api, pr, run, history)
    return (
        perform(api, pr, run, selected[1], selected[0], dry)
        if selected
        else "no eligible next action"
    )


def reconcile(api, dry):
    # Existing sweep repairs missed/cancelled webhook delivery, with the same
    # lock and exact-head receipts. Scan only recent PR CI and use the same rules.
    now = datetime.now(timezone.utc)  # noqa: UP017 - keep Python 3.10 compatibility
    since = (now - timedelta(hours=18)).strftime("%Y-%m-%dT%H:%M:%SZ")
    for run in api.rows(
        f"actions/runs?event=pull_request&status=completed&created={quote('>=' + since)}",
        "workflow_runs",
    ):
        if not numeric(run.get("id")) or run.get("run_attempt", 0) not in range(1, 6):
            continue
        path = (run.get("path") or "").removeprefix(".github/workflows/")
        if (
            not path
            or PRODUCTION.search(path)
            or (run.get("conclusion") not in (FAILURE | {"cancelled"}))
        ):
            continue
        print(handle(api, {"action": "completed", "workflow_run": run}, "completed", dry))


def execute():
    repo = os.environ["GITHUB_REPOSITORY"]
    if not enabled(
        os.environ.get("CHIEF_STAGE", ""), os.environ.get("CHIEF_STAGE4_REPOS", ""), repo
    ):
        return 0
    mode = os.environ.get("RETRY_MODE")
    if os.environ.get("GITHUB_RUN_ATTEMPT") != "1":
        return 0
    if mode == "sweep":
        reconcile(GitHub(repo), "--dry-run" in sys.argv)
        return 0
    if mode not in {"comment", "completed"}:
        return 0
    with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as file:
        event = json.load(file)
    print(handle(GitHub(repo), event, mode, "--dry-run" in sys.argv))
    return 0


def main():
    try:
        return execute()
    except (KeyError, TypeError, ValueError, RuntimeError, OSError, subprocess.SubprocessError):
        print(
            "::error::Stage 4 evidence or GitHub response was not confirmed. Inspect; do not retry blindly."
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
