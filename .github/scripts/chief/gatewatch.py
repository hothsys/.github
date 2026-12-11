#!/usr/bin/env python3
"""Admiral Worlock gatewatch: re-dispatches gate runs that died on infrastructure. NO AI.

A gate run that failed for a retryable infrastructure reason (a reusable could
not be resolved after a v2 tag move, or the runner itself died) leaves a
PR red until a human re-runs it. This pass lists this repo's recent failed gate runs,
keeps only the latest failed run per PR, and re-dispatches the gate when the run's job
log matches a known infrastructure pattern. A legit red (test failures, review state,
policy) never matches, so it is never re-run.

One re-dispatch per failed run, decided in code from the marker in our own earlier
comments on the PR. Main-branch and review-attachment failures without a PR are skipped:
the digest and the human watch cover main.

Environment: GH_TOKEN, REPO, optional BOT_LOGIN, MAX_DISPATCHES (3), LOOKBACK_HOURS (6).
Flag: --dry-run
"""

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

MARK = "<!-- admiral-worlock-gatewatch run=%s -->"
GATE_WORKFLOW = "chief-gate.yml"
PERMISSION_DENIALS = (
    "Resource not accessible by integration",
    "The permissions requested are not granted to this installation",
)
INFRA_PATTERNS = (
    # GitHub's action/resolver prefix: a reusable ref that no longer resolves after a tag move.
    "Unable to resolve action",
    # Runner-side deaths, GitHub's standard messages.
    "lost communication with the server",
    "The runner has received a shutdown signal",
)


def matched_infra(log_text):
    """The first infrastructure pattern present in the log, or None."""
    if any(denial in log_text for denial in PERMISSION_DENIALS):
        return None
    for pat in INFRA_PATTERNS:
        if pat in log_text:
            return pat
    return None


def already_handled(comments, run_id, bot):
    """True when we already commented about this failed run on the PR."""
    needle = MARK % run_id
    return any(
        (c.get("user") or {}).get("login") == bot and needle in (c.get("body") or "")
        for c in comments
    )


def comment_text(run_id, pattern, pr_number):
    return "\n".join(
        [
            MARK % run_id,
            f"The gate run on this PR failed on infrastructure ({pattern}), not on the PR. "
            "I dispatched a fresh gate run.",
            "",
            "## Action Items",
            "None",
        ]
    )


# ---------- GitHub I/O ----------
def gh(args, check=True):
    r = subprocess.run(["gh", *args], capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(
            "gh {} failed: {}".format(" ".join(args[:3]), (r.stderr or r.stdout).strip()[:300])
        )
    return r.stdout


def api_list(path, *, object_key=None):
    out, dec, i = [], json.JSONDecoder(), 0
    text = gh(["api", path, "--paginate"]).strip()
    while i < len(text):
        obj, j = dec.raw_decode(text, i)
        i = j
        while i < len(text) and text[i].isspace():
            i += 1
        out.extend(obj[object_key] if object_key else obj)
    return out


def latest_failed_per_pr(runs, all_runs):
    """The newest failed run for each PR number, from newest-first workflow runs.

    A failed run is dropped when a newer run (any conclusion) already exists for
    the same PR: a push or a human already re-ran it, so a re-dispatch would be
    redundant. Run ids increase with creation time.
    """
    newest_any = {}
    for run in all_runs:
        prs = run.get("pull_requests") or []
        if prs and prs[0]["number"] not in newest_any:
            newest_any[prs[0]["number"]] = run["id"]
    by_pr = {}
    for run in runs:
        prs = run.get("pull_requests") or []
        if not prs:
            continue
        n = prs[0]["number"]
        if n not in by_pr and run["id"] >= newest_any.get(n, 0):
            by_pr[n] = run
    return by_pr


def main():
    dry = "--dry-run" in sys.argv
    repo = os.environ["REPO"]
    bot = os.environ.get("BOT_LOGIN", "admiral-worlock[bot]")
    cap = int(os.environ.get("MAX_DISPATCHES", "3"))
    since = datetime.now(timezone.utc) - timedelta(  # noqa: UP017 (datetime.UTC needs Python 3.11+; stay py310-compatible)
        hours=int(os.environ.get("LOOKBACK_HOURS", "6"))
    )
    all_runs = api_list(
        f"repos/{repo}/actions/workflows/{GATE_WORKFLOW}/runs?per_page=30",
        object_key="workflow_runs",
    )
    runs = [
        r
        for r in all_runs
        if r.get("conclusion") == "failure"
        and datetime.fromisoformat(r["created_at"].replace("Z", "+00:00")) >= since
    ]
    sent = 0
    for pr_number, run in sorted(latest_failed_per_pr(runs, all_runs).items()):
        if sent >= cap:
            break
        run_id = run["id"]
        try:
            jobs = json.loads(gh(["api", f"repos/{repo}/actions/runs/{run_id}/jobs"]))["jobs"]
            if any(j["conclusion"] != "failure" for j in jobs if j.get("conclusion")):
                continue  # a re-run already recovered part of it; leave it to the gate
            log = gh(["api", f"repos/{repo}/actions/jobs/{jobs[0]['id']}/logs"], check=False)
            pattern = matched_infra(log)
            if not pattern:
                print(
                    f"#{pr_number}: run {run_id} no retryable infrastructure failure found, skipped"
                )
                continue
            comments = api_list(f"repos/{repo}/issues/{pr_number}/comments?per_page=100")
            if already_handled(comments, run_id, bot):
                continue
            print(
                f"#{pr_number}: run {run_id} failed on infrastructure ({pattern}), re-dispatching"
            )
            if dry:
                sent += 1
                continue
            gh(
                [
                    "api",
                    "-X",
                    "POST",
                    f"repos/{repo}/actions/workflows/{GATE_WORKFLOW}/dispatches",
                    "-f",
                    "ref=main",
                ]
            )
            sent += 1
            gh(
                [
                    "api",
                    "-X",
                    "POST",
                    f"repos/{repo}/issues/{pr_number}/comments",
                    "-f",
                    "body=" + comment_text(run_id, pattern, pr_number),
                ]
            )
        except Exception as e:
            print(f"#{pr_number}: error: {e}")
    print(f"done, {sent:d} re-dispatch(es){' (dry run)' if dry else ''}")


def run():
    return main()


if __name__ == "__main__":
    run()
