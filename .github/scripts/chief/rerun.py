"""Stage 4 pilot. No writes unless the original run, PR, workflow, job, and attempt agree."""

import hashlib
import json
import os
import re
import subprocess
import sys
from base64 import b64decode

REPO = "hothsys/matrix"
ROOT = f"repos/{REPO}"
WORKFLOW = ".github/workflows/tests.yml"
WORKFLOW_ID = 443076095
# Audited single-job, contents-read Tests workflow. Any workflow edit stops retries
# until a new policy is reviewed. No release, deployment, or dependent jobs.
WORKFLOW_HASH = "980ccbfea513979d25a8f4335a62405e892b5fa2de1cf8af9870d0805220d054"
AUTHORS = {"mindfazer", "VetchTheSpy"}
# Job may run repository-controlled code from the first custom step onward.
# Only provider failures in preflight can trigger the comment path.
PREFLIGHT = {"Set up job", "Run actions/checkout@v7", "Run actions/setup-python@v7"}
BOT = "admiral-worlock[bot]"
NO_RUNNER = "The job was not acquired by Runner of type hosted even after multiple attempts"
INFRA = re.compile(
    r"The runner has received a shutdown signal\.?|The runner has lost communication with the server\.?"
)
COMMAND = re.compile(r"@admiral-worlock rerun ([1-9][0-9]{0,18}) ([1-9][0-9]{0,18})")
MARK = re.compile(
    r"<!-- stage4-rerun run=(\d+) head=([0-9a-f]{40}) "
    r"lane=(capacity|comment) try=([012]) state=(reserved|accepted|exhausted) -->"
)
HOLD = {"needs-human", "no-chief", "hold", "on-hold", "do-not-merge"}


def gh(*args):
    proc = subprocess.run(["gh", "api", *args], capture_output=True, text=True)
    if proc.returncode:
        # Response details can include untrusted job text. Never leak them into Actions commands.
        raise RuntimeError("GitHub request failed")
    return proc.stdout


class GitHub:
    def get(self, path):
        return json.loads(gh(path))

    def list(self, path, key=None):
        sep = "&" if "?" in path else "?"
        data = json.loads(gh(f"{path}{sep}per_page=100", "--paginate", "--slurp"))
        rows = [row for page in data for row in (page[key] if key else page)]
        if key and {page["total_count"] for page in data} != {len(rows)}:
            raise ValueError("incomplete data")
        if len(rows) != len({row["id"] for row in rows}):
            raise ValueError("duplicate data")
        return rows

    def annotations(self, path):
        return [
            entry
            for page in json.loads(gh(f"{path}/annotations?per_page=100", "--paginate", "--slurp"))
            for entry in page
        ]

    def comment(self, number, body):
        return json.loads(
            gh(f"{ROOT}/issues/{number}/comments", "-X", "POST", "-f", f"body={body}")
        )

    def update_comment(self, comment, body):
        gh(f"{ROOT}/issues/comments/{comment}", "-X", "PATCH", "-f", f"body={body}")

    def start(self, job):
        response = gh("--include", f"{ROOT}/actions/jobs/{job}/rerun", "-X", "POST")
        return bool(re.match(r"HTTP/\S+ 201\b", response))


def approved_workflow(api, ref):
    file = api.get(f"{ROOT}/contents/{WORKFLOW}?ref={ref}")
    return (
        file.get("encoding") == "base64"
        and hashlib.sha256(b64decode(file["content"])).hexdigest() == WORKFLOW_HASH
    )


def original_run(run, run_id):
    return (
        run.get("id") == run_id
        and run.get("workflow_id") == WORKFLOW_ID
        and run.get("path") == WORKFLOW
        and run.get("name") == "Tests"
        and run.get("event") == "pull_request"
        and run.get("status") == "completed"
        and (run.get("head_repository") or {}).get("full_name") == REPO
        and (run.get("repository") or {}).get("full_name") == REPO
        and isinstance(run.get("head_sha"), str)
        and re.fullmatch(r"[0-9a-f]{40}", run["head_sha"]) is not None
    )


def valid_pr(pr, run):
    head, base = pr.get("head") or {}, pr.get("base") or {}
    return (
        pr.get("state") == "open"
        and pr.get("draft") is False
        and not ({label["name"].casefold() for label in pr["labels"]} & HOLD)
        and head.get("sha") == run["head_sha"]
        and head.get("ref") == run["head_branch"]
        and (head.get("repo") or {}).get("full_name") == REPO
        and (base.get("repo") or {}).get("full_name") == REPO
        and base.get("ref") == (base.get("repo") or {}).get("default_branch")
        and re.fullmatch(r"[0-9a-f]{40}", base.get("sha", "")) is not None
    )


def pr_for_run(api, run, number=None):
    if number is None:
        refs = api.list(f"{ROOT}/commits/{run['head_sha']}/pulls")
        matches = [pr["number"] for pr in refs if valid_pr(pr, run)]
        if len(matches) != 1:
            return None
        number = matches[0]
    pr = api.get(f"{ROOT}/pulls/{number}")
    return pr if pr.get("number") == number and valid_pr(pr, run) else None


def one_job(api, run):
    jobs = api.list(f"{ROOT}/actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs", "jobs")
    if len(jobs) != 1:
        return None
    job = jobs[0]
    if (
        job.get("name") != "tests"
        or job.get("status") != "completed"
        or job.get("head_sha") != run["head_sha"]
        or job.get("run_id") != run["id"]
        or job.get("run_attempt") != run["run_attempt"]
        or type(job.get("id")) is not int
        or job["id"] <= 0
        or job.get("labels") != ["ubuntu-24.04"]
    ):
        return None
    return job


def failure_type(api, job):
    url = job.get("check_run_url") or ""
    match = re.fullmatch(
        r"https://api\.github\.com/" + re.escape(ROOT) + r"/check-runs/([1-9][0-9]*)", url
    )
    if not match:
        return None
    check_path = f"{ROOT}/check-runs/{match[1]}"
    check = api.get(check_path)
    if (
        (check.get("app") or {}).get("slug") != "github-actions"
        or check.get("head_sha") != job["head_sha"]
        or check.get("status") != "completed"
        or check.get("conclusion") != job.get("conclusion")
        or check.get("details_url")
        != f"https://github.com/{REPO}/actions/runs/{job['run_id']}/job/{job['id']}"
    ):
        return None
    # Check annotations have no IDs; only GitHub's exact infrastructure messages matter.
    failures = [
        entry["message"].strip()
        for entry in api.annotations(check_path)
        if entry["annotation_level"] == "failure"
    ]
    if (
        job.get("conclusion") == "cancelled"
        and type(job.get("runner_id")) is int
        and job["runner_id"] == 0
        and job.get("steps") == []
        and failures == [NO_RUNNER]
    ):
        return "capacity"
    if (
        job.get("conclusion") == "failure"
        and type(job.get("runner_id")) is int
        and job["runner_id"] > 0
        and job.get("steps")
        and failures
        and all(INFRA.fullmatch(message) for message in failures)
        and all(
            s.get("name") in PREFLIGHT
            or (s.get("conclusion") == "skipped" and s.get("started_at") is None)
            for s in job["steps"]
        )
    ):
        return "comment"
    return None


def request(event):
    if event.get("action") != "created" or not event.get("issue", {}).get("pull_request"):
        return None
    actor = event.get("sender", {}).get("login")
    comment = event.get("comment", {})
    match = COMMAND.fullmatch((comment.get("body") or "").strip())
    n = event["issue"].get("number")
    if (
        not match
        or type(n) is not int
        or n < 1
        or actor not in AUTHORS
        or (comment.get("user") or {}).get("login") != actor
        or comment.get("author_association") not in {"OWNER", "MEMBER", "COLLABORATOR"}
    ):
        return None
    return n, int(match[1]), int(match[2])


def records(api, number, run):
    result, receipts = {}, {}
    for comment in api.list(f"{ROOT}/issues/{number}/comments"):
        if (comment.get("user") or {}).get("login") != BOT:
            continue
        marker = MARK.fullmatch((comment.get("body") or "").partition("\n")[0])
        if marker and int(marker[1]) == run["id"] and marker[2] == run["head_sha"]:
            key = marker[3], int(marker[4])
            if key in result:
                raise ValueError("duplicate retry record")
            result[key] = marker[5]
            receipts[key] = comment
    return result, receipts


def note(run, lane, counter, state, message, human=False):
    mark = (
        f"<!-- stage4-rerun run={run['id']} head={run['head_sha']} "
        f"lane={lane} try={counter} state={state} -->"
    )
    link = f"https://github.com/{REPO}/actions/runs/{run['id']}"
    action = "- @hgosalia: Check the failed Tests job before another attempt." if human else "None"
    return f"{mark}\n{message} ([run]({link})).\n\n## Action Items\n{action}"


def handle(api, event, mode, dry=False):
    if mode == "comment":
        command = request(event)
        if not command:
            return "ignored: no authorized command"
        number, run_id, job_id = command
    else:
        payload = event.get("workflow_run") or {}
        run_id, number, job_id = payload.get("id"), None, None
        if (
            event.get("action") != "completed"
            or type(run_id) is not int
            or run_id < 1
            or not original_run(payload, run_id)
        ):
            return "ignored: unrelated workflow event"
    path = f"{ROOT}/actions/runs/{run_id}"
    run = api.get(path)
    if not original_run(run, run_id) or type(run.get("run_attempt")) is not int:
        return "ignored: unverified workflow"
    attempt = run["run_attempt"]
    if mode != "comment" and (
        payload["head_sha"] != run["head_sha"] or payload["run_attempt"] != attempt
    ):
        return "ignored: stale workflow event"
    pr = pr_for_run(api, run, number)
    if not pr or not all(
        approved_workflow(api, ref) for ref in (run["head_sha"], pr["base"]["sha"])
    ):
        return "ignored: no exact live PR or approved workflow version"
    number = pr["number"]
    history, receipts = records(api, number, run)
    job = one_job(api, run)
    if not job or (job_id is not None and job["id"] != job_id):
        return "ignored: unverified job identity"
    if job["conclusion"] == "success":
        return "passed: no more retries"
    if run.get("conclusion") not in {"cancelled", "failure"}:
        return "ignored: ineligible run conclusion"
    lane = failure_type(api, job)
    actor = (run.get("triggering_actor") or {}).get("login")
    if mode == "comment":
        # Both categories use exactly the same handoff. The agent owns retry 1;
        # Admiral may perform retry 2 only after a matching failure on both attempts.
        if attempt != 2 or not lane or history or actor not in AUTHORS:
            return "ignored: no verified first retry by mindfazer or Vetch"
        initial = api.get(f"{path}/attempts/1")
        if (
            not original_run(initial, run_id)
            or initial.get("run_attempt") != 1
            or initial["head_sha"] != run["head_sha"]
            or initial["head_branch"] != run["head_branch"]
            or initial.get("conclusion") not in {"failure", "cancelled"}
        ):
            return "ignored: no verified original failure"
        first_job = one_job(api, initial)
        if not first_job or failure_type(api, first_job) != lane:
            return "ignored: original failure and first retry do not match"
    elif attempt == 3 and actor == BOT and len(history) == 1:
        (prior_lane, counter), state = next(iter(history.items()))
        if counter != 2 or state != "accepted":
            return "ignored: no verified Admiral retry"
        if lane == "capacity":
            # Same private-state mechanism for both lanes. Only the final
            # reporting differs: capacity is a quiet Digest note, never a ping.
            receipt = receipts[(prior_lane, 2)]
            first, sep, rest = receipt["body"].partition("\n")
            mark = first.replace(f"lane={prior_lane}", "lane=capacity").replace(
                "state=accepted", "state=exhausted"
            )
            if not dry:
                api.update_comment(receipt["id"], mark + sep + rest)
            return "exhausted: capacity, digest only, no more retries"
        if prior_lane == "comment" and job["conclusion"] == "failure":
            if not dry:
                api.comment(
                    number, note(run, "comment", 0, "exhausted", "Retry limit reached", True)
                )
            return "exhausted: owner review, no more retries"
        return "stopped: no additional retry"
    else:
        return "ignored: no eligible next attempt"
    counter = 2
    if dry:
        return f"would queue {lane} try {counter} for run {run_id} job {job['id']}"
    receipt = api.comment(
        number, note(run, lane, counter, "reserved", f"Checking {lane} retry {counter}")
    )
    fresh = api.get(path)
    live_pr = pr_for_run(api, fresh, number) if original_run(fresh, run_id) else None
    if (
        not live_pr
        or any(
            fresh.get(k) != run.get(k)
            for k in ("head_sha", "run_attempt", "conclusion", "triggering_actor")
        )
        or live_pr["base"]["sha"] != pr["base"]["sha"]
        or one_job(api, fresh) != job
    ):
        return "stopped: evidence changed before the retry"
    # Reservation survives timeouts and cancellation. A missing confirmation can never
    # authorize a repeat; GitHub does not offer an atomic expected-attempt guard.
    if not api.start(job["id"]):
        raise RuntimeError("Retry not confirmed; inspect the original run")
    api.update_comment(
        receipt["id"], note(run, lane, counter, "accepted", f"Queued {lane} retry {counter}")
    )
    return f"queued {lane} try {counter}"


def main():
    if os.environ.get("CHIEF_STAGE") != "4" or os.environ.get("GITHUB_REPOSITORY") != REPO:
        print("Stage 4 retries are disabled in this repository.")
        return 0
    with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as file:
        event = json.load(file)
    mode = {"issue_comment": "comment", "workflow_run": "completed"}.get(
        os.environ.get("GITHUB_EVENT_NAME")
    )
    if not mode or os.environ.get("GITHUB_RUN_ATTEMPT") != "1":
        return 0
    command = request(event) if mode == "comment" else None
    if mode == "comment" and (not command or str(command[1]) != os.environ.get("REQUEST_RUN")):
        return 0
    try:
        print(handle(GitHub(), event, mode, "--dry-run" in sys.argv))
    except (TypeError, KeyError, ValueError, RuntimeError):
        print(
            "::error::Stage 4 retry evidence or API response was not confirmed. Check the original run; do not retry blindly."
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
