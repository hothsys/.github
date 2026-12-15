"""The gate counts an approval only when its commit matches the exact head being merged:
a changed candidate must earn a fresh review (#588). No network."""
import importlib.util, pathlib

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
OLD = "e" * 40
GREEN = [{"name": "tests", "status": "completed", "conclusion": "success"}]
CFG = {"bot": "admiral-worlock[bot]", "approvers": ["VetchTheSpy"], "stage": "2"}
PR = {"user": {"login": "someone"}, "head": {"sha": HEAD}, "labels": [], "number": 1,
      "additions": 5, "deletions": 1}
def approval(commit):
    return [{"state": "APPROVED", "user": {"login": "VetchTheSpy"}, "commit_id": commit,
             "submitted_at": "2026-12-14T01:00:00Z", "author_association": "MEMBER"}]

d = g.decide(PR, ["app/main.py"], approval(OLD), 0, GREEN, [], [], CFG)
check("approval on a superseded commit is not counted", d["approved_by"], [])
check("the report says the approval is stale", "older commit" in d["why"], True)
check("no merge on a stale approval", d["action"] == "merge", False)

d = g.decide(PR, ["app/main.py"], approval(HEAD), 0, GREEN, [], [], CFG)
check("approval on the head commit is counted", d["approved_by"], ["VetchTheSpy"])
print("FAILURES:", fails) if fails else print("all stale-review checks passed")
raise SystemExit(1 if fails else 0)
