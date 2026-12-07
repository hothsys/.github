"""Tests for the CI infrastructure re-run decision. No network."""
import importlib.util, pathlib, sys

root = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("chief_ci_rerun", root / ".github/scripts/chief-ci-rerun.py")
c = importlib.util.module_from_spec(spec)
spec.loader.exec_module(c)
fails = 0
def check(name, a, b):
    global fails
    if a == b: print("ok  ", name)
    else: print("FAIL", name, a, b); fails += 1

SHA = "7ed3ee4"
def run(attempt=1, conclusion="cancelled", event="pull_request", sha=SHA):
    return {"run_attempt": attempt, "conclusion": conclusion, "event": event, "head_sha": sha}
JOBS = [{"id": 1, "name": "test", "conclusion": "cancelled"}]
def ann(msg, level="failure"): return {1: [{"annotation_level": level, "message": msg}]}
NOT_ACQUIRED = "The job was not acquired by Runner of type hosted even after multiple attempts"
def d(r, jobs=JOBS, a=None, heads=(SHA,)):
    return c.decide(r, jobs, a if a is not None else ann(NOT_ACQUIRED), list(heads))[0]

check("not acquired by a runner: re-run", d(run()), True)
check("internal server error: re-run", d(run(), a=ann("Internal server error. Correlation ID: abc")), True)
check("lost communication: re-run", d(run(conclusion="failure"), a=ann("The self-hosted runner lost communication with the server.")), True)
check("marker case is ignored", d(run(), a=ann("THE JOB WAS NOT ACQUIRED BY RUNNER OF TYPE HOSTED")), True)
check("a warning-level annotation counts", d(run(), a=ann(NOT_ACQUIRED, "warning")), True)
check("the capacity notice alone does not count", d(run(), a=ann("Due to capacity constraints, jobs targeting macOS arm64 runners may experience longer queue times.", "notice")), False)
check("attempt 2 is never re-run", d(run(attempt=2)), False)
check("a success is left alone", d(run(conclusion="success")), False)
check("a real test failure is left alone", d(run(conclusion="failure"), jobs=[{"id": 1, "name": "test", "conclusion": "failure"}], a=ann("Process completed with exit code 1.")), False)
check("a concurrency cancel is left alone", d(run(), a=ann("Canceling since a higher priority waiting request for CI-main exists", "notice")), False)
check("a cancel with no annotation is left alone", d(run(), a={1: []}), False)
check("a job that passed does not count", d(run(conclusion="failure"), jobs=[{"id": 1, "name": "test", "conclusion": "success"}]), False)
check("a stale PR run (newer head) is left alone", d(run(), heads=("abc1234",)), False)
check("a PR run with no open PR is left alone", d(run(), heads=()), False)
check("a push run needs no PR", d(run(event="push"), heads=()), True)
check("annotation text is data: no side effect", c.is_infra_message("internal server error; rm -rf /"), True)
check("empty message", c.is_infra_message(None), False)
sys.exit(1 if fails else 0)
