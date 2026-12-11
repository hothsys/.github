"""Tests for chief/gatewatch.py (hothsys/.github#516). No network: gh is replaced with a stub."""
import importlib.util, io, json, os, pathlib, sys
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone

root = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("chief_gatewatch", root / ".github/scripts/chief/gatewatch.py")
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)

fails = 0
def check(name, a, b):
    global fails
    if a == b: print("ok  ", name)
    else: print("FAIL", name, a, b); fails += 1

BOT = "admiral-worlock[bot]"
NOW = datetime.now(timezone.utc).isoformat()

def run(id_, pr=None, conclusion="failure", created=NOW):
    return {"id": id_, "conclusion": conclusion, "created_at": created,
            "pull_requests": [] if pr is None else [{"number": pr}]}

# matched_infra: known infrastructure patterns only
check("integration permission denial is not retried", g.matched_infra("Resource not accessible by integration"), None)
check("mint permission denial overrides a retryable signal",
      g.matched_infra("The permissions requested are not granted to this installation\nThe runner has received a shutdown signal"), None)
check("resolver failure matches", g.matched_infra("Unable to resolve action `hothsys/.github/.github/workflows/reusable-chief-gate.yml@v2`"),
      "Unable to resolve action")
check("runner death matches", g.matched_infra("The runner has received a shutdown signal"),
      "The runner has received a shutdown signal")
check("a test failure does not match", g.matched_infra("FAILED tests/test_x.py::test_y - assert 1 == 2"), None)
check("a review state does not match", g.matched_infra("changes requested by vetch"), None)

# latest_failed_per_pr: newest per PR, PR-less runs dropped, newer run wins
runs = [run(30, pr=7), run(20, pr=7), run(25), run(10, pr=9)]
by_pr = g.latest_failed_per_pr(runs, runs)
check("one run per PR, the newest", {k: v["id"] for k, v in by_pr.items()}, {7: 30, 9: 10})
recovered = [run(31, pr=7, conclusion="success")]
by_pr = g.latest_failed_per_pr(runs, recovered + runs)  # API order: newest first
check("a newer successful run suppresses the re-dispatch", {k: v["id"] for k, v in by_pr.items()}, {9: 10})

# already_handled: one re-dispatch per failed run
marked = [{"user": {"login": BOT}, "body": g.MARK % 30 + "\n..."}]
check("same run already handled", g.already_handled(marked, 30, BOT), True)
check("a different failed run is fresh", g.already_handled(marked, 31, BOT), False)
check("someone else quoting the marker does not count",
      g.already_handled([{"user": {"login": "dev"}, "body": g.MARK % 30}], 30, BOT), False)

# main() end to end, gh stubbed
def run_main(runs, logs, comments_by_issue, reject_dispatch=False, reject_comment=False):
    posted, dispatched = [], []
    def fake_gh(args, check=True):
        if any("dispatches" in a for a in args):
            if reject_dispatch:
                raise RuntimeError("dispatch refused")
            dispatched.append(" ".join(args)); return ""
        if any("/logs" in a for a in args):
            jid = int([a for a in args if "/logs" in a][0].split("/")[-2])
            return logs[jid]
        if any("/runs?" in a for a in args):
            return json.dumps({"total_count": len(runs), "workflow_runs": runs})
        if any(a.endswith("/jobs") for a in args):
            rid = int([a for a in args if a.endswith("/jobs")][0].split("/")[-2])
            return json.dumps({"jobs": [{"id": rid * 10 + 1, "conclusion": "failure"}]})
        if "-X" in args:
            if reject_comment:
                raise RuntimeError("comment refused")
            posted.append(args[-1]); return ""
        return ""
    original_api_list = g.api_list
    def fake_api_list(path, **kwargs):
        if "/runs?" in path: return original_api_list(path, **kwargs)
        return comments_by_issue.get(int(path.split("/")[4]), [])
    old = (g.gh, g.api_list, sys.argv, dict(os.environ))
    buf = io.StringIO()
    try:
        g.gh, g.api_list = fake_gh, fake_api_list
        sys.argv = ["chief.py gatewatch"]
        os.environ["REPO"] = "o/r"
        with redirect_stdout(buf):
            g.main()
    finally:
        g.gh, g.api_list, sys.argv, _e = old
        os.environ.clear(); os.environ.update(_e)
    return posted, dispatched, buf.getvalue()

infra_run = run(30, pr=7)
real_fail = run(29, pr=8)
posted, dispatched, out = run_main([infra_run, real_fail],
                                   {301: "The runner has received a shutdown signal", 291: "FAILED tests/test_gate.py::test_x"}, {})
check("an infra failure gets one re-dispatch", len(dispatched), 1)
check("the comment carries the run marker", (g.MARK % 30) in posted[0], True)
check("the run reports the re-dispatch", "done, 1 re-dispatch(es)" in out, True)

posted, dispatched, out = run_main([infra_run], {301: "FAILED tests/test_gate.py::test_x"}, {})
check("a real failure is never re-dispatched", (len(posted), len(dispatched)), (0, 0))
check("the skip is reported", "no retryable infrastructure failure found, skipped" in out, True)

posted, dispatched, out = run_main([infra_run],
                                   {301: "The runner has received a shutdown signal"},
                                   {7: [{"user": {"login": BOT}, "body": g.MARK % 30}]})
check("same run: no second re-dispatch", (len(posted), len(dispatched)), (0, 0))

old_run = run(5, pr=7, created=(datetime.now(timezone.utc) - timedelta(hours=7)).isoformat())
posted, dispatched, out = run_main([old_run], {301: "The runner has received a shutdown signal"}, {})
check("a run older than the lookback is ignored", (len(posted), len(dispatched)), (0, 0))

retry_log = {301: "The runner has received a shutdown signal"}
posted, dispatched, out = run_main([infra_run], retry_log, {}, reject_dispatch=True)
check("rejected dispatch does not leave a success marker", (posted, dispatched), ([], []))
check("rejected dispatch is reported", "dispatch refused" in out, True)

posted, dispatched, out = run_main([infra_run], retry_log, {}, reject_comment=True)
check("accepted dispatch counts even if the comment fails", (len(dispatched), "done, 1 re-dispatch(es)" in out), (1, True))

print("FAILURES:", fails)
sys.exit(1 if fails else 0)
