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
check(
    "draft waits",
    cr.merge_decision({"draft": True, "mergeable_state": "clean"}, ok, []),
    (False, "draft"),
)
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
check(
    "red CI waits",
    cr.merge_decision(pr, [run("completed", "failure")], []),
    (False, "CI not green"),
)


with patch.object(cr.subprocess, "run", return_value=CompletedProcess([], 0, stdout="{}")) as gh:
    cr.comment(373, "Unblocked.\n\n## Action Items\nNone")
    check("gh reads the comment from stdin", gh.call_args.args[0][-2:], ["--input", "-"])
    check(
        "stdin contains the exact comment JSON",
        json.loads(gh.call_args.kwargs["input"]),
        {"body": "Unblocked.\n\n## Action Items\nNone"},
    )

# A rejected POST exits visibly before saving or marking the reaction seen.
responses = iter(
    [
        CompletedProcess([], 0, stdout='[{"number":373}]'),
        CompletedProcess([], 0, stdout='[{"id":17,"created_at":"2026-12-11T17:28:38Z"}]'),
        CompletedProcess([], 0, stdout='[{"id":99,"content":"+1","user":{"login":"hgosalia"}}]'),
        CompletedProcess([], 1, stdout="", stderr="HTTP 422"),
    ]
)
state = {"seen": {}, "pending_merges": {}}
out = io.StringIO()
code = None
with (
    patch.object(cr.subprocess, "run", side_effect=responses),
    patch.object(cr, "load_state", return_value=state),
    patch.object(cr, "save_state") as save,
    redirect_stdout(out),
):
    try:
        cr.run()
    except SystemExit as e:
        code = e.code
check(
    "rejected comment is a visible failing step",
    (code, "::error::" in out.getvalue(), "HTTP 422" in out.getvalue()),
    (1, True, True),
)
check("rejected comment does not consume the reaction", (state["seen"], save.called), ({}, False))


# A rocket records the exact head it approved, and a later head aborts safely.
def pr_view(number, sha, state="open", draft=False, mergeable_state="clean"):
    return {
        "number": number,
        "state": state,
        "draft": draft,
        "mergeable_state": mergeable_state,
        "head": {"sha": sha},
    }


class FakeAPI:
    def __init__(self, pr_head):
        self.pr_head = pr_head
        self.merged = []
        self.commented = []

    def __call__(self, path, method="GET", payload=None):
        if path.endswith("/issues?state=open&per_page=100"):
            return []
        if path.endswith("/pulls?state=open&per_page=100"):
            return [pr_view(9, self.pr_head)]
        if path.endswith("/issues/9/reactions"):
            return [rxn(99, "rocket", "hgosalia")]
        if "/pulls/9" in path and method == "GET" and not path.endswith("/reviews?per_page=100"):
            return pr_view(9, self.pr_head)
        if "/pulls?state=open" in path:
            return [pr_view(9, self.pr_head)]
        if "/check-runs" in path:
            return {"check_runs": ok}
        if path.endswith("/pulls/9/reviews?per_page=100"):
            return []
        if path.endswith("/issues/9/comments") and method == "POST":
            self.commented.append(payload["body"])
            return {"id": 10}
        raise AssertionError(path)


def run_pending(reaction_head, latest_head):
    fake = FakeAPI(latest_head)
    state = {
        "seen": {"99": 1},
        "pending_merges": {"9": {"reaction_id": 99, "at": 1, "sha": reaction_head}},
    }
    out = io.StringIO()
    with (
        patch.object(cr, "api", side_effect=fake),
        patch.object(
            cr.subprocess, "run", return_value=CompletedProcess([], 0, stdout="{}")
        ) as cli,
        patch.object(cr, "load_state", return_value=state),
        patch.object(cr, "save_state", side_effect=lambda saved: state.update(saved)),
        redirect_stdout(out),
    ):
        cr.run()
    return state, fake, cli, out.getvalue()


state, fake, cli, text = run_pending("aaa111", "aaa111")
check(
    "rocket merge needs no approval",
    fake.commented,
    ["Merged on the Boss's rocket reaction.\n\n## Action Items\nNone"],
)
check(
    "exact head merge matches the reviewed SHA",
    cli.call_args.args[0][-2:],
    ["--match-head-commit", "aaa111"],
)

state, fake, cli, text = run_pending("aaa111", "bbb222")
check("moved head drops the queued merge", state["pending_merges"], {})
check("moved head never calls merge", cli.call_count, 0)
check("moved head says why", "head moved since the rocket" in text, True)
check(
    "moved head asks for a fresh decision",
    fake.commented,
    [
        "The head changed after the Boss's rocket reaction, so the queued merge was dropped. React again on the current head to approve it.\n\n## Action Items\nNone"
    ],
)


# A fresh rocket on the new head records it and merges that exact SHA.
class FreshAPI(FakeAPI):
    def __call__(self, path, method="GET", payload=None):
        if path.endswith("/issues/9/reactions"):
            return [rxn(100, "rocket", "hgosalia")]
        if path.endswith("/issues/9/comments") and method == "POST":
            self.commented.append(payload["body"])
            return {"id": 11}
        return super().__call__(path, method, payload)


class SecondPending:
    def __init__(self):
        self.value = {
            "seen": {},
            "pending_merges": {"9": {"reaction_id": 99, "at": 1, "sha": "aaa111"}},
        }

    def load(self):
        return self.value

    def save(self, saved):
        self.value = saved


second = SecondPending()
fake = FreshAPI("bbb222")
out = io.StringIO()
with (
    patch.object(cr, "api", side_effect=fake),
    patch.object(cr.subprocess, "run", return_value=CompletedProcess([], 0, stdout="{}")) as cli,
    patch.object(cr, "load_state", side_effect=second.load),
    patch.object(cr, "save_state", side_effect=second.save),
    redirect_stdout(out),
):
    cr.run()
check("fresh rocket merges and clears the stale pending SHA", second.value["pending_merges"], {})
check(
    "fresh head merges the new reviewed SHA",
    cli.call_args.args[0][-2:],
    ["--match-head-commit", "bbb222"],
)
check(
    "fresh head merge still needs no approval",
    fake.commented,
    ["Merged on the Boss's rocket reaction.\n\n## Action Items\nNone"],
)


# Legacy pending entries queued before head recording fail closed.
def run_pending_legacy():
    fake = FakeAPI("ccc333")
    state = {"seen": {"99": 1}, "pending_merges": {"9": {"reaction_id": 99, "at": 1}}}
    out = io.StringIO()
    with (
        patch.object(cr, "api", side_effect=fake),
        patch.object(
            cr.subprocess, "run", return_value=CompletedProcess([], 0, stdout="{}")
        ) as cli,
        patch.object(cr, "load_state", return_value=state),
        patch.object(cr, "save_state", side_effect=lambda saved: state.update(saved)),
        redirect_stdout(out),
    ):
        cr.run()
    return state, fake, cli, out.getvalue()


state, fake, cli, text = run_pending_legacy()
check("legacy pending without a recorded head never calls merge", cli.call_count, 0)
check("legacy pending entry is dropped", state["pending_merges"], {})
check("legacy pending says why", "predates head recording" in text, True)
check(
    "legacy pending asks for a fresh decision",
    fake.commented,
    [
        "This merge was queued before the reviewed head was recorded, so there is no commit on record to merge safely. React again on the current head to approve it.\n\n## Action Items\nNone"
    ],
)

if fails:
    sys.exit(1)
print("all react tests passed")
