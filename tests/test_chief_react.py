"""Tests for the reaction trigger (#416). No network."""

import importlib.util
import io
import json
import os
import pathlib
import sys
from contextlib import redirect_stdout
from subprocess import CompletedProcess
from unittest.mock import patch

root = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "chief_react", root / ".github/scripts/chief/react.py"
)
cr = importlib.util.module_from_spec(spec)
sys.modules["chief_react"] = cr
os.environ.setdefault("REPO", "hothsys/x")
spec.loader.exec_module(cr)

fails = 0


def check(name, a, e):
    global fails
    if a == e:
        print("ok  ", name)
    else:
        print("FAIL", name, a, e)
        fails += 1


def rxn(rid, content, login):
    return {"id": rid, "content": content, "user": {"login": login}}


# Only the Boss's reactions of the named kind count, and seen ids never refire.
rxns = [
    rxn(1, "+1", "hgosalia"),
    rxn(2, "+1", "VetchTheSpy"),
    rxn(3, "rocket", "hgosalia"),
    rxn(4, "heart", "hgosalia"),
    rxn(5, "+1", "hgosalia"),
]
check("only the Boss's thumbs-up", [r["id"] for r in cr.new_reactions(rxns, "+1", {})], [1, 5])
check(
    "seen reactions are skipped",
    [r["id"] for r in cr.new_reactions(rxns, "+1", {"1": 1, "5": 1})],
    [],
)
check("rocket picks the rocket", [r["id"] for r in cr.new_reactions(rxns, "rocket", {})], [3])

# CI green: every run completed successfully; empty is not green.
def run(s, c):
    return {"status": s, "conclusion": c}

check("all success is green", cr.checks_green([run("completed", "success")]), True)
check("skipped counts as green", cr.checks_green([run("completed", "skipped")]), True)
check("in progress is not green", cr.checks_green([run("in_progress", None)]), False)
check("a failure is not green", cr.checks_green([run("completed", "failure")]), False)
check("no checks at all is not green", cr.checks_green([]), False)

# Merge decision for a rocket-marked PR.
pr = {"draft": False, "mergeable_state": "clean"}
ok = [run("completed", "success")]
check("green PR merges", cr.merge_decision(pr, ok, []), (True, "green"))
check("draft waits", cr.merge_decision({"draft": True, "mergeable_state": "clean"}, ok, []), (False, "draft"))
check(
    "conflicts wait",
    cr.merge_decision({"draft": False, "mergeable_state": "dirty"}, ok, []),
    (False, "merge conflicts"),
)
check(
    "requested changes wait",
    cr.merge_decision(pr, ok, [{"state": "CHANGES_REQUESTED", "user": {"login": "VetchTheSpy"}}]),
    (False, "changes requested"),
)
check(
    "a later approval clears an earlier change request",
    cr.merge_decision(
        pr,
        ok,
        [
            {"state": "CHANGES_REQUESTED", "user": {"login": "VetchTheSpy"}},
            {"state": "APPROVED", "user": {"login": "VetchTheSpy"}},
        ],
    ),
    (True, "green"),
)
check("red CI waits", cr.merge_decision(pr, [run("completed", "failure")], []), (False, "CI not green"))


with patch.object(cr.subprocess, "run", return_value=CompletedProcess([], 0, stdout="{}")) as gh:
    cr.comment(373, "Unblocked.\n\n## Action Items\nNone")
    check("gh reads the comment from stdin", gh.call_args.args[0][-2:], ["--input", "-"])
    check("stdin contains the exact comment JSON", json.loads(gh.call_args.kwargs["input"]),
          {"body": "Unblocked.\n\n## Action Items\nNone"})

# A rejected POST exits visibly before saving or marking the reaction seen.
responses = iter([
    CompletedProcess([], 0, stdout='[{"number":373}]'),
    CompletedProcess([], 0, stdout='[{"id":17,"created_at":"2026-12-11T17:28:38Z"}]'),
    CompletedProcess([], 0, stdout='[{"id":99,"content":"+1","user":{"login":"hgosalia"}}]'),
    CompletedProcess([], 1, stdout="", stderr="HTTP 422"),
])
state = {"seen": {}, "pending_merges": {}}
out = io.StringIO()
code = None
with (patch.object(cr.subprocess, "run", side_effect=responses),
      patch.object(cr, "load_state", return_value=state),
      patch.object(cr, "save_state") as save,
      redirect_stdout(out)):
    try:
        cr.run()
    except SystemExit as e:
        code = e.code
check("rejected comment is a visible failing step", (code, "::error::" in out.getvalue(), "HTTP 422" in out.getvalue()), (1, True, True))
check("rejected comment does not consume the reaction", (state["seen"], save.called), ({}, False))

if fails:
    sys.exit(1)
print("all react tests passed")
