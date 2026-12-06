"""Tests for the blocking graph in chief-digest.py. No network."""
import importlib.util, pathlib, sys

root = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("chief_digest", root / ".github/scripts/chief-digest.py")
d = importlib.util.module_from_spec(spec)
spec.loader.exec_module(d)

def no_api(*a, **k):
    raise AssertionError("the blocking graph must not call the API")
d.api = no_api

issues = [
    {"number": 1, "title": "Epic", "body": "umbrella", "assignees": []},
    {"number": 2, "title": "Child of the epic", "body": "", "assignees": []},
    {"number": 3, "title": "Needs two", "body": "Blocked by #2", "assignees": []},
]
prs = [{"number": 9, "title": "Fix one", "body": "Closes #2", "user": {"login": "mindfazer"}}]
blocked, linked = d.blocking_graph("o/r", issues, prs)
got = sorted((b["issue"], b["kind"]) for b in blocked)
fails = 0
def check(name, a, b):
    global fails
    if a == b: print("ok  ", name)
    else: print("FAIL", name, a, b); fails += 1
check("only explicit blockers are listed", got, [(2, "closes"), (3, "blocked-by")])
check("no sub-issue entries", [b for b in blocked if b["kind"] == "sub-issue"], [])
sys.exit(1 if fails else 0)
