"""Stage 4 retry controller. The current PR head and original GitHub run own the budget."""

import json
import os
import re
import subprocess
import sys
from base64 import b64decode
from contextlib import contextmanager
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
    r"job=([0-9a-f]{64}(?:,[0-9a-f]{64}){0,24}) attempt=([1-9][0-9]{0,2}) "
    r"slot=(auto|one|two|stop) state=(reserved|accepted|exhausted) -->"
)
GREEN = {"success", "neutral", "skipped"}
FAILURE = {"failure", "timed_out", "startup_failure"}

EXPECTED_ERRORS = (
    KeyError,
    TypeError,
    ValueError,
    RuntimeError,
    OSError,
    subprocess.SubprocessError,
)


class RetryProblem(RuntimeError):
    # Closed vocabulary only: do not display subprocess errors or provider text.
    def __init__(self, stage, outcome="unresolved"):
        super().__init__(f"stage={stage} result={outcome}")


class RetryResponseUnclear(RuntimeError):
    pass


@contextmanager
def at_stage(stage):
    try:
        yield
    except RetryProblem:
        raise
    except EXPECTED_ERRORS:
        raise RetryProblem(stage) from None


def bounded_retries_enabled(stage, repo):
    return (
        bool(re.fullmatch(r"[1-9][0-9]{0,2}", stage))
        and int(stage) >= 4
        and REPO.fullmatch(repo) is not None
    )


def public_repo(metadata, repo, identity, *, event=False):
    if not isinstance(metadata, dict) or not numeric(identity):
        return False
    owner = metadata.get("owner")
    return (
        metadata.get("full_name") == repo
        and type(metadata.get("id")) is int
        and metadata["id"] == identity
        and isinstance(owner, dict)
        and owner.get("login") == "hothsys"
        and metadata.get("private") is False
        and (metadata["visibility"] == "public" if "visibility" in metadata else event)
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
    def __init__(self, repo, identity=None):
        self.repo = repo
        self.identity = identity
        self.root = f"repos/{repo}"
        self.agents, self.muse_login = agent_logins()

    def require_public(self):
        # The caller payload only routes the job. Recheck live identity and
        # visibility before every retry or tracking write, without caching.
        if not public_repo(json.loads(gh(self.root)), self.repo, self.identity):
            raise ValueError("repository is not verified public")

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
        self.require_public()
        return json.loads(
            gh(f"{self.root}/issues/{number}/comments", "-X", "POST", "-f", f"body={body}")
        )

    def reserve(self, number, body):
        with at_stage("evidence"):
            self.require_public()
        target = f"{self.root}/issues/{number}/comments"
        try:
            response = subprocess.run(
                ["gh", "api", "--include", target, "-X", "POST", "-f", f"body={body}"],
                capture_output=True,
                text=True,
                timeout=25,
            )
        except (OSError, subprocess.SubprocessError):
            raise RetryResponseUnclear from None
        status = re.match(r"HTTP/\S+ (\d{3})\b", response.stdout)
        if status and status[1] in {"400", "401", "403", "404", "410", "422"}:
            raise RetryProblem("reservation", "write-refused")
        if response.returncode or not status or status[1] != "201":
            raise RetryResponseUnclear
        _, sep, payload = response.stdout.partition("\n\n")
        if not sep:
            raise RetryResponseUnclear
        try:
            return json.loads(payload)
        except (TypeError, ValueError):
            raise RetryResponseUnclear from None

    def edit(self, ident, body):
        self.require_public()
        return json.loads(
            gh(f"{self.root}/issues/comments/{ident}", "-X", "PATCH", "-f", f"body={body}")
        )

    def hold(self, number):
        self.require_public()
        gh(f"{self.root}/issues/{number}/labels", "-X", "POST", "-f", "labels[]=needs-human")

    def start(self, ident, *, failed=False):
        with at_stage("evidence"):
            self.require_public()
        target = (
            f"actions/runs/{ident}/rerun-failed-jobs" if failed else f"actions/jobs/{ident}/rerun"
        )
        try:
            response = subprocess.run(
                ["gh", "api", "--include", f"{self.root}/{target}", "-X", "POST"],
                capture_output=True,
                text=True,
                timeout=25,
            )
        except (OSError, subprocess.SubprocessError):
            raise RetryResponseUnclear from None
        status = re.match(r"HTTP/\S+ (\d{3})\b", response.stdout)
        if status and status[1] in {"401", "403", "404"}:
            raise RetryProblem("request", "refused")
        if response.returncode != 0 or not status or status[1] != "201":
            raise RetryResponseUnclear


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
        # On an attempt after the original, a capacity-cancelled target has
        # already used the allowance. Ordinary test failures are unchanged.
        and (
            job.get("conclusion") in FAILURE
            or (run["run_attempt"] == 1 and no_runner(api, run, job))
        )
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


def receipt(api, run, jobs, slot, state, text, *, human=False):
    keys = ",".join(sorted(job_key(job) for job in jobs))
    marker = (
        f"<!-- stage4-retry head={run['head_sha']} run={run['id']} job={keys} "
        f"attempt={run['run_attempt']} slot={slot} state={state} -->"
    )
    link = f"https://github.com/{api.repo}/actions/runs/{run['id']}"
    if len(jobs) == 1:
        link += f"/job/{jobs[0]['id']}"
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
    return record[0] == run["id"] and job_key(job) in record[1].split(",")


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


def choose_command(api, pr, rid, jid, requester, history, *, before=None):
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
        if before is not None:
            finished = run.get("updated_at")
            if not isinstance(finished, str) or timestamp(finished) > before:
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
        if (
            0 < len(bad) <= 25
            and len({job_key(job) for job in bad}) == len(bad)
            and all(is_leaf(graph, job["name"]) and no_runner(api, run, job) for job in bad)
        ):
            return "auto", bad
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
            return after, [job]
        if eligible(api, graph, run, job):
            return after, [job]
    if run["run_attempt"] > 1 and any(
        is_leaf(graph, job["name"]) and no_runner(api, run, job) for job in jobs
    ):
        return "capacity_limit", []
    return None


def matching_new_attempt(api, pr, run, jobs, reserved, marker):
    """One bounded read-back after an unclear POST. This function never writes."""
    number, rid, attempt = pr["number"], run["id"], run["run_attempt"] + 1
    original_actor = reserved.get("user") or {}
    if original_actor.get("login") != BOT or not numeric(original_actor.get("id")):
        return False
    current = api.get(f"pulls/{number}")
    next_run = api.get(f"actions/runs/{rid}")
    now_actor = next_run.get("triggering_actor") or {}
    if (
        current.get("number") != number
        or not pr_ok(current, api.repo)
        or current["head"]["sha"] != pr["head"]["sha"]
        or current["head"]["ref"] != pr["head"]["ref"]
        or current["base"]["sha"] != pr["base"]["sha"]
        or any(
            next_run.get(k) != run.get(k)
            for k in (
                "id",
                "workflow_id",
                "head_sha",
                "head_branch",
                "event",
                "path",
            )
        )
        or any(
            (next_run.get(k) or {}).get("full_name") != api.repo
            for k in (
                "repository",
                "head_repository",
            )
        )
        or next_run.get("run_attempt") != attempt
        or now_actor.get("login") != BOT
        or now_actor.get("id") != original_actor["id"]
        or next_run.get("status")
        not in {"queued", "requested", "waiting", "pending", "in_progress", "completed"}
        or timestamp(next_run["updated_at"]) < timestamp(reserved["created_at"])
        or timestamp(next_run["updated_at"]) <= timestamp(run["updated_at"])
    ):
        return False
    entry = api.get(f"issues/comments/{reserved['id']}")
    if (
        entry.get("id") != reserved["id"]
        or entry.get("issue_url") != f"https://api.github.com/{api.root}/issues/{number}"
        or (entry.get("user") or {}).get("login") != BOT
        or (entry.get("user") or {}).get("id") != original_actor["id"]
        or entry.get("created_at") != reserved["created_at"]
        or entry.get("body") != marker
    ):
        return False
    response = api.get(f"actions/runs/{rid}/attempts/{attempt}/jobs?per_page=100")
    entries = response.get("jobs")
    if (
        not isinstance(entries, list)
        or not 0 < len(entries) <= 100
        or response.get("total_count") != len(entries)
    ):
        return False
    exact = {j["name"]: j["id"] for j in jobs}
    new_targets = [j for j in entries if j.get("name") in exact and j.get("run_attempt") == attempt]
    return (
        len(new_targets) == len(exact)
        and {j.get("name") for j in new_targets} == exact.keys()
        and len({j.get("id") for j in new_targets}) == len(new_targets)
        and all(
            j.get("head_sha") == run["head_sha"]
            and j.get("run_id") == rid
            and numeric(j.get("id"))
            and j["id"] not in exact.values()
            and j.get("status") in {"queued", "waiting", "pending", "in_progress", "completed"}
            for j in new_targets
        )
    )


def valid_reservation(api, number, item, marker):
    if not isinstance(item, dict) or not isinstance(item.get("user"), dict):
        return False
    return (
        numeric(item.get("id"))
        and item["user"].get("login") == BOT
        and numeric(item["user"].get("id"))
        and item.get("issue_url") == f"https://api.github.com/{api.root}/issues/{number}"
        and isinstance(item.get("created_at"), str)
        and item.get("body") == marker
    )


def reservation_readback(api, number, run, marker):
    """Classify an unclear write without moving the retry forward."""
    try:
        when = run["updated_at"]
        original_time = timestamp(when)
        current = api.get(f"actions/runs/{run['id']}")
        if not isinstance(current, dict) or any(
            current.get(k) != run.get(k)
            for k in (
                "id",
                "workflow_id",
                "path",
                "head_sha",
                "head_branch",
                "event",
                "repository",
                "head_repository",
                "run_attempt",
                "status",
                "conclusion",
                "triggering_actor",
                "updated_at",
            )
        ):
            return "original-attempt-unverified"
        rows = api.get(f"issues/{number}/comments?per_page=100&since={quote(when, safe='')}")
        if not isinstance(rows, list) or len(rows) >= 100:
            return "record-unverified"
        matches = [
            row
            for row in rows
            if valid_reservation(api, number, row, marker)
            and timestamp(row["created_at"]) >= original_time
        ]
        return "record-found-no-retry" if len(matches) == 1 else "record-unverified"
    except EXPECTED_ERRORS:
        return "record-unverified"


def perform(api, pr, run, jobs, slot, dry):
    number = pr["number"]
    if dry:
        return f"would {slot} on PR {number}, run {run['id']}, jobs {[job['id'] for job in jobs]}"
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
    ):
        return "stopped: stage=evidence result=changed-before-write"
    fresh_jobs = jobs_for(api, latest)
    if any(job not in fresh_jobs for job in jobs) or (
        slot == "auto" and [job for job in fresh_jobs if job.get("conclusion") not in GREEN] != jobs
    ):
        return "stopped: stage=evidence result=exact-job-set-changed"
    if slot == "stop":
        # Never tag an inapplicable head or mention anyone before we have a
        # durable terminal receipt. The existing Digest lists the PR normally.
        with at_stage("reservation"):
            api.comment(
                number,
                receipt(
                    api,
                    run,
                    jobs,
                    slot,
                    "exhausted",
                    "CI is still red after two Admiral retries",
                    human=True,
                ),
            )
            api.hold(number)
        return "exhausted: owner notified and PR held"
    marker = receipt(api, run, jobs, slot, "reserved", "Checking one CI retry")
    try:
        reserved = api.reserve(number, marker)
    except RetryProblem:
        raise
    except EXPECTED_ERRORS:
        reserved = None
    if not valid_reservation(api, number, reserved, marker):
        outcome = reservation_readback(api, number, run, marker)
        raise RetryProblem("reservation", outcome)
    # Reserve before calling GitHub. An ambiguous reply is never retried blind.
    # Recheck the current SHA and attempt again after that network write.
    last_pr, last_run = api.get(f"pulls/{number}"), api.get(f"actions/runs/{run['id']}")
    if (
        not pr_ok(last_pr, api.repo)
        or not run_ok(last_run, last_pr, api.repo)
        or any(
            last_run.get(k) != run.get(k)
            for k in (
                "id",
                "head_sha",
                "run_attempt",
                "triggering_actor",
                "status",
                "conclusion",
            )
        )
        or last_pr["base"]["sha"] != pr["base"]["sha"]
    ):
        return "stopped: stage=evidence result=original-attempt-changed"
    last_jobs = jobs_for(api, last_run)
    if any(job not in last_jobs for job in jobs) or (
        len(jobs) > 1 and [job for job in last_jobs if job.get("conclusion") not in GREEN] != jobs
    ):
        return "stopped: stage=evidence result=exact-job-set-changed"
    recovered = False
    try:
        if len(jobs) > 1:
            api.start(run["id"], failed=True)
        else:
            api.start(jobs[0]["id"])
    except RetryProblem:
        raise  # A verified denial or preflight error is not an ambiguous POST.
    except EXPECTED_ERRORS:
        with at_stage("confirmation"):
            recovered = matching_new_attempt(api, pr, run, jobs, reserved, marker)
        if not recovered:
            raise RetryProblem("request") from None
    with at_stage("confirmation"):
        accepted = receipt(api, run, jobs, slot, "accepted", "Queued one CI retry")
        updated = api.edit(reserved["id"], accepted)
        if (
            not isinstance(updated, dict)
            or updated.get("id") != reserved["id"]
            or (updated.get("user") or {}).get("login") != BOT
            or updated.get("body") != accepted
        ):
            raise RetryProblem("confirmation")
    return f"stage={'confirmation' if recovered else 'request'} result=accepted slot={slot}"


def handle(api, event, mode, dry=False, expected=None, replay_before=None):
    if mode == "comment":
        cmd = requested(event, api.agents)
        if not cmd:
            return "ignored: no verified command"
        number, rid, jid, actor = cmd
        if expected is not None and number != expected:
            return "ignored: PR lock does not match the request"
        pr = api.get(f"pulls/{number}")
        if pr.get("number") != number or not pr_ok(pr, api.repo):
            return "ignored: PR not safe or no longer open"
        history = ledger(api, number, pr["head"]["sha"])
        hits = choose_command(api, pr, rid, jid, actor, history, before=replay_before)
        if len(hits) != 1:
            if len(hits) > 1 and not dry and replay_before is None:
                args = ", ".join(f"`{r['id']} {j['id']}`" for r, j in hits[:5])
                # Code spans avoid retriggering the command and nothing asks the owner.
                api.comment(
                    number,
                    f"More than one CI job qualifies. Add the run and job IDs: {args}. No retry started.\n\n## Action Items\nNone",
                )
            return "no verified unique eligible target; use RUN_ID JOB_ID if there is more than one"
        run, job = hits[0]
        return perform(api, pr, run, [job], "one", dry)
    payload = event.get("workflow_run") or {}
    rid = payload.get("id")
    if event.get("action") != "completed" or not numeric(rid):
        return "ignored: no completed workflow run"
    run = api.get(f"actions/runs/{rid}")
    if any(run.get(k) != payload.get(k) for k in ("id", "head_sha", "run_attempt")):
        return "ignored: superseded run event"
    pr = pr_from_run(api, run)
    if (
        not pr
        or not pr_ok(pr, api.repo)
        or not run_ok(run, pr, api.repo)
        or (expected is not None and pr["number"] != expected)
    ):
        return "ignored: exact live PR or run not verified"
    history = ledger(api, pr["number"], run["head_sha"])
    selected = choose_event(api, pr, run, history)
    if selected and selected[0] == "capacity_limit":
        return "stage=evidence result=capacity-allowance-used"
    return (
        perform(api, pr, run, selected[1], selected[0], dry)
        if selected
        else "no eligible next action"
    )


def discover(api, mode, event):
    if mode == "comment":
        cmd = requested(event, api.agents)
        return [cmd[0]] if cmd else []
    if mode == "completed":
        run = event.get("workflow_run") or {}
        if event.get("action") != "completed" or not numeric(run.get("id")):
            return []
        pr = pr_from_run(api, run)
        return [pr["number"]] if pr and pr_ok(pr, api.repo) else []
    if mode != "sweep":
        return []
    # Open PRs and assigned issues, ordered so active items are seen first.
    items = api.rows("issues?state=open&sort=updated&direction=desc")
    numbers = [
        i["number"]
        for i in items
        if numeric(i.get("number"))
        and (
            i.get("pull_request")
            or set(api.agents) & {(u.get("login") or "").casefold() for u in i.get("assignees", [])}
        )
        and not ({x["name"].casefold() for x in i.get("labels", [])} & (HOLD | {"digest"}))
    ]
    return list(dict.fromkeys(numbers))[:30]


def timestamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def recover_comments(api, issue, recent, dry):
    # A thin caller using a legacy queue can discard an event before this
    # controller sees it. Replay only a recent, unedited, authorized comment
    # against a current-head run that had already completed when it was sent.
    number = issue["number"]
    comments = api.rows(f"issues/{number}/comments")
    for comment in reversed(comments):
        created = comment.get("created_at")
        if not created or comment.get("updated_at") != created:
            continue
        sent = timestamp(created)
        if sent < recent:
            continue
        event = {
            "action": "created",
            "issue": issue,
            "sender": comment.get("user"),
            "comment": comment,
        }
        if not requested(event, api.agents):
            continue
        result = handle(api, event, "comment", dry, expected=number, replay_before=sent)
        print(result)
        # An ambiguous API response or reservation is never a reason to fall
        # back to an older comment. Newest authorized command is authoritative.
        return


def reconcile(api, number, dry):
    # A sweep item is isolated by the exact same per-PR lock as live events.
    issue = api.get(f"issues/{number}")
    if not issue.get("pull_request"):
        return False
    pr = api.get(f"pulls/{number}")
    if not pr_ok(pr, api.repo):
        return False
    now = datetime.now(timezone.utc)  # noqa: UP017 - keep Python 3.10 compatibility
    recent = now - timedelta(hours=18)
    since = recent.strftime("%Y-%m-%dT%H:%M:%SZ")
    head = pr["head"]["sha"]
    failed = False
    for run in api.rows(
        f"actions/runs?event=pull_request&head_sha={head}&status=completed&created={quote('>=' + since)}",
        "workflow_runs",
    ):
        rid = run.get("id") if isinstance(run, dict) else None
        try:
            if not numeric(rid) or not numeric(run.get("run_attempt")):
                raise ValueError("invalid run metadata")
            path = (run.get("path") or "").removeprefix(".github/workflows/")
            if (
                not path
                or PRODUCTION.search(path)
                or run.get("conclusion") not in (FAILURE | {"cancelled"})
            ):
                continue
            print(
                handle(
                    api,
                    {"action": "completed", "workflow_run": run},
                    "completed",
                    dry,
                    expected=number,
                )
            )
        except EXPECTED_ERRORS as exc:
            safe = str(exc) if isinstance(exc, RetryProblem) else "stage=evidence result=unresolved"
            print(
                f"::error::CI retry {safe} PR #{number} run {rid if numeric(rid) else 'unknown'}; continued the sweep."
            )
            failed = True
    try:
        recover_comments(api, issue, recent, dry)
    except EXPECTED_ERRORS as exc:
        safe = str(exc) if isinstance(exc, RetryProblem) else "stage=evidence result=unresolved"
        print(f"::error::CI retry {safe} while checking comments for PR #{number}.")
        failed = True
    return failed


def execute():
    repo = os.environ["GITHUB_REPOSITORY"]
    if not bounded_retries_enabled(os.environ.get("CHIEF_STAGE", ""), repo):
        return 0
    mode = os.environ.get("RETRY_MODE")
    if os.environ.get("GITHUB_RUN_ATTEMPT") != "1":
        return 0
    if mode not in {"comment", "completed", "sweep"}:
        return 0
    with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as file:
        event = json.load(file)
    metadata = event.get("repository")
    identity = metadata.get("id") if isinstance(metadata, dict) else None
    if not public_repo(metadata, repo, identity, event=True):
        return 0
    api = GitHub(repo, identity)
    with at_stage("discovery" if "--discover" in sys.argv else "evidence"):
        api.require_public()
    if "--discover" in sys.argv:
        with at_stage("discovery"):
            items = discover(api, mode, event)
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            output.write(f"items={json.dumps(items, separators=(',', ':'))}\n")
        return 0
    target = os.environ.get("RETRY_PR", "")
    if not ID.fullmatch(target):
        return 0
    number, dry = int(target), "--dry-run" in sys.argv
    if mode == "sweep":
        failed = reconcile(api, number, dry)
        import obligations

        obligations.sweep(api, number, dry)
        return 1 if failed else 0
    with at_stage("evidence"):
        print(handle(api, event, mode, dry, expected=number))
    return 0


def main():
    try:
        return execute()
    except RetryProblem as exc:
        print(f"::error::CI retry {exc}; no repeat request.")
        return 1
    except EXPECTED_ERRORS:
        print("::error::CI retry stage=evidence result=unresolved; no repeat request.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
