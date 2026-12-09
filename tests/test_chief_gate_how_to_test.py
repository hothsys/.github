"""Tests for the How to test note in the gate report (hothsys/.github#404). No network.

A substantial PR (a behavior change, so not only docs, tests, markdown or images)
without a How to test section gets a note in the report. The note is guidance,
never a gate: it does not change the PR's state or action.
"""
import importlib.util, pathlib, sys

root = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("chief_gate", root / ".github/scripts/chief-gate.py")
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)
fails = 0
def check(name, a, b):
    global fails
    if a == b: print("ok  ", name)
    else:
        fails += 1
        print("FAIL", name, "got", repr(a), "want", repr(b))

CFG = {"bot": "admiral-worlock[bot]", "approvers": ["VetchTheSpy", "mindfazer"], "stage": "1"}

def pr(body):
    return {"number": 7, "title": "fix: x", "user": {"login": "mindfazer"},
            "labels": [], "head": {"sha": "abc123"}, "additions": 10, "deletions": 2,
            "body": body, "assignees": [], "requested_reviewers": [], "mergeable_state": "clean"}

def decide(body, files):
    return g.decide(pr(body), files, [], 0, [], [], [], CFG)

NOTE = "no How to test section"

d = decide("Closes #1\n\nSome body.", ["server.py"])
check("behavior change without the section: flagged", d["no_how_to_test"], True)
check("the note is in the report", NOTE in g.report_body(d, "1"), True)
check("the note changes nothing else", (d["state"], d["action"]), ("pending", "wait"))

d = decide("Closes #1\n\n## 🧪 How to test\n\n1. Run it.", ["server.py"])
check("behavior change with the section: not flagged", d["no_how_to_test"], False)
check("no note in the report", NOTE in g.report_body(d, "1"), False)

d = decide("Closes #1\n\nhow to test: manually", ["server.py"])
check("the words anywhere in the body count", d["no_how_to_test"], False)

d = decide("Closes #1", ["docs/guide.md"])
check("a docs-only PR is minor: not flagged", d["no_how_to_test"], False)

d = decide("Closes #1", ["tests/test_x.py"])
check("a tests-only PR is minor: not flagged", d["no_how_to_test"], False)

d = decide(None, ["server.py"])
check("an empty body on a behavior change: flagged", d["no_how_to_test"], True)

d = decide("Closes #1", ["server.py", "README.md"])
check("a code plus docs mix is substantial: flagged", d["no_how_to_test"], True)

d = decide("Closes #1", ["logo.png"])
check("an images-only PR is minor: not flagged", d["no_how_to_test"], False)

sys.exit(1 if fails else 0)
