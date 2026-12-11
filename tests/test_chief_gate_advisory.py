"""Advisory-check tests (#459): an approved PR whose only red checks are advisory reports
awaiting merge ("Ready for a human to press Merge"), the report names the advisory checks,
and a failing required check keeps the waiting-on-CI wording. Exercises decide() and
report_body() with in-memory data; no network."""
import importlib.util, pathlib, sys

root = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("chief_gate", root / ".github/scripts/chief/gate.py")
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)
fails = 0
def check(name, a, b):
    global fails
    if a == b: print("ok  ", name)
    else:
        fails += 1
        print("FAIL", name, "got", repr(a), "want", repr(b))

HEAD = "f" * 40
ADVISORY_RUN = {"name": "tests", "status": "completed", "conclusion": "failure"}
REQUIRED_RUN = {"name": "lint", "status": "completed", "conclusion": "failure"}
GREEN_RUN = {"name": "lint", "status": "completed", "conclusion": "success"}

def approved_pr(check_runs, advisory):
    pr = {"number": 7, "title": "fix: a thing", "body": "", "labels": [],
          "user": {"login": "mindfazer"}, "mergeable_state": "clean", "head": {"sha": HEAD},
          "additions": 10, "deletions": 2, "requested_reviewers": [], "assignees": []}
    reviews = [{"user": {"login": "VetchTheSpy"}, "state": "APPROVED", "submitted_at": "2026-12-10T00:00:00Z",
                "commit_id": HEAD, "author_association": "MEMBER"}]
    cfg = {"stage": "2", "bot": "admiral-worlock[bot]", "approvers": {"VetchTheSpy"}, "advisory": advisory}
    return g.decide(pr, ["src/app.py"], reviews, 0, check_runs, [], [], cfg)

# 1. Approved on the latest commit, only the advisory check red -> success, awaiting human merge.
d = approved_pr([ADVISORY_RUN, GREEN_RUN], {"tests"})
check("advisory-only red is success", d["state"], "success")
check("advisory-only red awaits a human", d["action"], "wait_human")
check("advisory-only flagged", d["advisory_only"], True)
check("advisory failures named", d["advisory_failures"], ["tests"])
check("why names the advisory check", "only advisory checks failing: tests" in d["why"], True)
check("next step is merge-ready", g.next_step_text(d, "2"), "Ready for a human to press Merge.")
check("report names the advisory check", "failing (advisory only: tests)" in g.report_body(d, "2"), True)

# 2. A failing REQUIRED check keeps the old behavior.
d = approved_pr([ADVISORY_RUN, REQUIRED_RUN], {"tests"})
check("required failure is failure", d["state"], "failure")
check("required failure wording", d["why"], "CI is failing")
check("required failure not advisory-only", d["advisory_only"], False)
check("next step stays waiting", g.next_step_text(d, "2"), "Waiting. Nothing for the Boss to do yet.")

# 3. Unset advisory list: every check is required, so the same red check blocks.
d = approved_pr([ADVISORY_RUN, GREEN_RUN], set())
check("unset advisory means required", d["state"], "failure")
check("unset advisory keeps wording", d["why"], "CI is failing")

# 4. Advisory red never auto-merges, even risk:low at stage 2.
pr = {"number": 8, "title": "docs: a line", "body": "", "labels": [],
      "user": {"login": "mindfazer"}, "mergeable_state": "clean", "head": {"sha": HEAD},
      "additions": 1, "deletions": 0, "requested_reviewers": [], "assignees": []}
reviews = [{"user": {"login": "VetchTheSpy"}, "state": "APPROVED", "submitted_at": "2026-12-10T00:00:00Z",
            "commit_id": HEAD, "author_association": "MEMBER"}]
d = g.decide(pr, ["README.md"], reviews, 0, [ADVISORY_RUN], [], [], {"stage": "2", "bot": "admiral-worlock[bot]", "approvers": {"VetchTheSpy"}, "advisory": {"tests"}})
check("risk:low with advisory red does not auto-merge", d["action"], "wait_human")
check("risk:low advisory red still success", d["state"], "success")

# 5. Names, not job ids: a differently cased or partial name does not match.
d = approved_pr([ADVISORY_RUN, GREEN_RUN], {"Tests"})
check("exact names only", d["state"], "failure")

# 6. Commit statuses count too: an advisory legacy status does not block.
d = g.decide(pr, ["README.md"], reviews, 0, [GREEN_RUN],
             [{"context": "ci/old", "state": "failure"}], [], {"stage": "2", "bot": "admiral-worlock[bot]", "approvers": {"VetchTheSpy"}, "advisory": {"ci/old"}})
check("advisory status context is advisory", d["state"], "success")
check("advisory status named", d["advisory_failures"], ["ci/old"])

# 7. NEVER_ADVISORY (#492): the two guard suites stay required even when the variable names them.
GUARD_RUN = {"name": "Screenshot core tests", "status": "completed", "conclusion": "failure",
             "started_at": "2026-12-10T00:00:00Z", "completed_at": "2026-12-10T00:01:00Z",
             "head_sha": HEAD, "html_url": "https://x/guard"}
d = approved_pr([GUARD_RUN], {"Screenshot core tests"})
check("a named guard suite is never advisory", d["state"], "failure")
check("a named guard suite is a required failure", d["advisory_only"], False)

print("FAILURES:", fails)
sys.exit(1 if fails else 0)
