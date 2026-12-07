#!/usr/bin/env python3
"""Re-run a CI run once when a runner infrastructure error cancelled or failed it. No AI.

Called from a workflow_run (completed) event. It acts only when:
  - the run is attempt 1 and its conclusion is cancelled or failure,
  - the run is still current (for a pull request run, its commit is still the PR head),
  - a failed or cancelled job carries an infrastructure annotation (see INFRA_MARKERS).
Then it calls rerun-failed-jobs once. Attempt 2 is never re-run, so a real outage ends as one red check.
A normal test failure, and a cancel caused by a newer push (concurrency), match no marker and are left alone.

Environment: GH_TOKEN (the workflow's GITHUB_TOKEN, actions: write), REPO (owner/name), RUN_ID.
Optional flag: --dry-run (print the decision, change nothing).
"""
import json, os, subprocess, sys

# Lowercase substrings of a check-run annotation message that mean "the runner failed, not the code".
INFRA_MARKERS = (
    "was not acquired by runner",
    "internal server error",
    "lost communication with the server",
)

def is_infra_message(message):
    m = (message or "").lower()
    return any(k in m for k in INFRA_MARKERS)

def decide(run, jobs, annotations, pr_heads):
    """Return (rerun: bool, reason: str). Pure function.
    run: workflow run dict. jobs: jobs of the latest attempt. annotations: {job_id: [annotation dicts]}.
    pr_heads: list of current head SHAs of the open PRs the run belongs to (empty for a push run)."""
    if run.get("run_attempt", 1) != 1: return False, "attempt %s: never re-run twice" % run.get("run_attempt")
    if run.get("conclusion") not in ("cancelled", "failure"): return False, "conclusion %s" % run.get("conclusion")
    if run.get("event") == "pull_request" and run.get("head_sha") not in pr_heads:
        return False, "the PR moved on or closed: this run is stale"
    for j in jobs:
        if j.get("conclusion") not in ("cancelled", "failure", "timed_out"): continue
        for a in annotations.get(j.get("id"), []):
            if a.get("annotation_level") == "failure" or a.get("annotation_level") == "warning":
                if is_infra_message(a.get("message")):
                    return True, "job %s: runner infrastructure error" % j.get("name")
    return False, "no infrastructure annotation: a real failure or a superseded run"

def gh(args, check=True):
    r = subprocess.run(["gh"] + args, capture_output=True, text=True)
    if check and r.returncode != 0:
        print("::warning::gh %s failed: %s" % (" ".join(args[:2]), r.stderr.strip()[:200]))
        return None
    return r.stdout

def get_json(path):
    out = gh(["api", path])
    return json.loads(out) if out else None

def main():
    repo, run_id = os.environ["REPO"], os.environ["RUN_ID"]
    dry = "--dry-run" in sys.argv
    run = get_json("repos/%s/actions/runs/%s" % (repo, run_id))
    if not run: return 0
    jobs = (get_json("repos/%s/actions/runs/%s/jobs?filter=latest&per_page=100" % (repo, run_id)) or {}).get("jobs", [])
    ann = {}
    if run.get("run_attempt", 1) == 1 and run.get("conclusion") in ("cancelled", "failure"):
        for j in jobs:
            if j.get("conclusion") in ("cancelled", "failure", "timed_out"):
                ann[j["id"]] = get_json("repos/%s/check-runs/%s/annotations?per_page=100" % (repo, j["id"])) or []
    heads = []
    for p in run.get("pull_requests") or []:
        pr = get_json("repos/%s/pulls/%s" % (repo, p["number"]))
        if pr and pr.get("state") == "open": heads.append(pr["head"]["sha"])
    rerun, why = decide(run, jobs, ann, heads)
    print("run %s: %s (%s)" % (run_id, "re-run" if rerun else "leave", why))
    if rerun and not dry:
        gh(["api", "-X", "POST", "repos/%s/actions/runs/%s/rerun-failed-jobs" % (repo, run_id)])
    return 0

if __name__ == "__main__":
    sys.exit(main())
