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


def rxn(rid, content, login, created_at=None):
    import datetime as _dt

    now = _dt.datetime.now(_dt.timezone.utc)  # noqa: UP017
    return {
        "id": rid,
        "content": content,
        "user": {"login": login},
        "created_at": created_at or now.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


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

check("thumbs-up Unblocked carries the board's unblock marker", "<!-- admiral-worlock-unblock -->" in cr.UNBLOCK_BODY, True)
check("thumbs-up Unblocked still ends in an Action Items block", cr.UNBLOCK_BODY.endswith("## Action Items\nNone"), True)

# A rejected POST exits visibly before saving or marking the reaction seen.
responses = iter(
    [
        CompletedProcess([], 0, stdout='[[{"number":373}]]'),
        CompletedProcess([], 0, stdout="[[]]"),
        CompletedProcess([], 0, stdout='[[{"id":17,"created_at":"2026-12-11T17:28:38Z"}]]'),
        CompletedProcess([], 0, stdout='[[{"id":99,"content":"+1","user":{"login":"hgosalia"}}]]'),
        CompletedProcess([], 0, stdout='[[{"id":17,"created_at":"2026-12-11T17:28:38Z"}]]'),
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
        "user": {"login": "VetchTheSpy"},
    }


class FakeAPI:
    def __init__(self, pr_head):
        self.pr_head = pr_head
        self.merged = []
        self.commented = []

    def pages(self, path, key):
        return [self(path)]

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
            return [{"state": "APPROVED", "commit_id": self.pr_head,
                     "submitted_at": "2020-01-01T00:00:00Z", "user": {"login": "mindfazer"},
                     "author_association": "COLLABORATOR"}]
        if path.endswith("/issues/9/comments?per_page=100"):
            return []
        if "/commits/" in path:
            return {"commit": {"committer": {"date": "2020-01-01T00:00:00Z"}}}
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
        patch.object(cr, "api_pages", side_effect=fake.pages),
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
check("moved head asks for a fresh decision", "React again" in fake.commented[0], True)
check("moved head records the drop permanently", "state=dropped" in fake.commented[0], True)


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
    patch.object(cr, "api_pages", side_effect=fake.pages),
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
check("fresh rocket records its head permanently", "state=recorded" in fake.commented[0] and "sha=bbb222" in fake.commented[0], True)
check("fresh head merge still needs no approval", fake.commented[-1], "Merged on the Boss's rocket reaction.\n\n## Action Items\nNone")


# Legacy pending entries queued before head recording fail closed.
def run_pending_legacy():
    fake = FakeAPI("ccc333")
    state = {"seen": {"99": 1}, "pending_merges": {"9": {"reaction_id": 99, "at": 1}}}
    out = io.StringIO()
    with (
        patch.object(cr, "api", side_effect=fake),
        patch.object(cr, "api_pages", side_effect=fake.pages),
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
check("legacy pending asks for a fresh decision", "React again" in fake.commented[0], True)


# Push after the rocket, before discovery: approval names the old head, so the
# newer head has no trusted exact-head record and never binds.
class PushedAfterAPI(FakeAPI):
    def __call__(self, path, method="GET", payload=None):
        if path.endswith("/pulls/9/reviews?per_page=100"):
            return [{"state": "APPROVED", "commit_id": "aaa111",
                     "submitted_at": "2020-01-01T00:00:00Z", "user": {"login": "mindfazer"},
                     "author_association": "COLLABORATOR"}]
        return super().__call__(path, method, payload)

fake = PushedAfterAPI("ddd444")
state = {"seen": {}, "pending_merges": {}}
with (patch.object(cr, "api", side_effect=fake), patch.object(cr, "api_pages", side_effect=fake.pages),
      patch.object(cr.subprocess, "run", return_value=CompletedProcess([], 0, stdout="{}")) as cli,
      patch.object(cr, "load_state", return_value=state), patch.object(cr, "save_state"),
      redirect_stdout(io.StringIO())):
    cr.run()
check("push after rocket never merges", cli.call_count, 0)
check("push after rocket queues nothing", state["pending_merges"], {})
check("push after rocket asks for a fresh decision", "React again" in fake.commented[0], True)
check("unverified binding records the drop permanently", "state=dropped" in fake.commented[0], True)

# Old rocket with no permanent record: do nothing instead of guessing.
class OldRocketAPI(FakeAPI):
    def __call__(self, path, method="GET", payload=None):
        if path.endswith("/issues/9/reactions"):
            return [rxn(98, "rocket", "hgosalia", "2020-01-01T00:00:00Z")]
        return super().__call__(path, method, payload)

fake = OldRocketAPI("aaa111")
state = {"seen": {}, "pending_merges": {}}
with (patch.object(cr, "api", side_effect=fake), patch.object(cr, "api_pages", side_effect=fake.pages),
      patch.object(cr.subprocess, "run", return_value=CompletedProcess([], 0, stdout="{}")) as cli,
      patch.object(cr, "load_state", return_value=state), patch.object(cr, "save_state"),
      redirect_stdout(io.StringIO())):
    cr.run()
check("old rocket without record never merges", (cli.call_count, state["pending_merges"], fake.commented), (0, {}, []))

# Cache loss: the permanent record restores the pending merge for the recorded head.
class RecordedAPI(FakeAPI):
    def __call__(self, path, method="GET", payload=None):
        if path.endswith("/issues/9/comments?per_page=100"):
            return [{"id": 5, "user": {"login": "admiral-worlock[bot]"},
                         "body": cr.rocket_marker(99, "aaa111", "recorded")}]
        return super().__call__(path, method, payload)

fake = RecordedAPI("aaa111")
state = {"seen": {}, "pending_merges": {}}
with (patch.object(cr, "api", side_effect=fake), patch.object(cr, "api_pages", side_effect=fake.pages),
      patch.object(cr.subprocess, "run", return_value=CompletedProcess([], 0, stdout="{}")) as cli,
      patch.object(cr, "load_state", return_value=state), patch.object(cr, "save_state"),
      redirect_stdout(io.StringIO())):
    cr.run()
check("record restores merge after cache loss", cli.call_args.args[0][-2:], ["--match-head-commit", "aaa111"])

# No approval on the exact head before the rocket: manual path, nothing binds.
class NoApprovalAPI(FakeAPI):
    def __call__(self, path, method="GET", payload=None):
        if path.endswith("/pulls/9/reviews?per_page=100"):
            return []
        return super().__call__(path, method, payload)

fake = NoApprovalAPI("aaa111")
state = {"seen": {}, "pending_merges": {}}
with (patch.object(cr, "api", side_effect=fake), patch.object(cr, "api_pages", side_effect=fake.pages),
      patch.object(cr.subprocess, "run", return_value=CompletedProcess([], 0, stdout="{}")) as cli,
      patch.object(cr, "load_state", return_value=state), patch.object(cr, "save_state"),
      redirect_stdout(io.StringIO())):
    cr.run()
check("unverified initial binding never merges", cli.call_count, 0)
check("unverified initial binding queues nothing", state["pending_merges"], {})
check("unverified initial binding stays manual", "stays manual" in fake.commented[0], True)

# Approval submitted after the rocket does not retroactively bind it.
def approval(login, assoc="COLLABORATOR", when="2020-01-01T00:00:00Z"):
    return {"state": "APPROVED", "commit_id": "aaa111", "submitted_at": when,
            "user": {"login": login}, "author_association": assoc}


check("approval after the rocket is not trusted",
      cr.trusted_head_approval(
          [approval("mindfazer", when="2999-01-01T00:00:00Z")],
          "aaa111", rxn(7, "rocket", "hgosalia"), "VetchTheSpy"), False)
check("trusted non-author approval on the exact head is trusted",
      cr.trusted_head_approval(
          [approval("mindfazer")],
          "aaa111", rxn(7, "rocket", "hgosalia"), "VetchTheSpy"), True)
check("ineligible reviewer approval is not trusted",
      cr.trusted_head_approval(
          [approval("drive-by", assoc="NONE")],
          "aaa111", rxn(7, "rocket", "hgosalia"), "VetchTheSpy"), False)
check("author approval is not trusted",
      cr.trusted_head_approval(
          [approval("VetchTheSpy")],
          "aaa111", rxn(7, "rocket", "hgosalia"), "VetchTheSpy"), False)

# A permanent record written by anyone but the Admiral is ignored on recovery:
# the fresh rocket binds only through the trusted approval, to the real head.
check("recovery record from a non-Admiral author is ignored",
      cr.rocket_record([{"user": {"login": "VetchTheSpy"},
                         "body": cr.rocket_marker(99, "evil111", "recorded")}], 99), None)
check("recovery record from the Admiral is trusted",
      cr.rocket_record([{"user": {"login": "admiral-worlock[bot]"},
                         "body": cr.rocket_marker(99, "aaa111", "recorded")}], 99),
      {"sha": "aaa111", "state": "recorded"})

class ForgedRecordAPI(FakeAPI):
    def __call__(self, path, method="GET", payload=None):
        if path.endswith("/issues/9/comments?per_page=100"):
            return [{"id": 5, "user": {"login": "VetchTheSpy"},
                     "body": cr.rocket_marker(99, "evil111", "recorded")}]
        return super().__call__(path, method, payload)

fake = ForgedRecordAPI("aaa111")
state = {"seen": {}, "pending_merges": {}}
with (patch.object(cr, "api", side_effect=fake), patch.object(cr, "api_pages", side_effect=fake.pages),
      patch.object(cr.subprocess, "run", return_value=CompletedProcess([], 0, stdout="{}")) as cli,
      patch.object(cr, "load_state", return_value=state), patch.object(cr, "save_state"),
      redirect_stdout(io.StringIO())):
    cr.run()
check("forged recovery record never merges its SHA",
      cli.call_args.args[0][-2:], ["--match-head-commit", "aaa111"])

# Exercise actual pagination, then the ready handler, with a mocked transport.
class PagedRead:
    def __init__(self, hit_id, *, shifted=False, truncated=False):
        self.hit_id = hit_id
        self.shifted = shifted
        self.truncated = truncated
        self.comment_calls = 0
        self.posts = []
        self.reaction_paths = []
        self.gh_calls = []

    def __call__(self, cmd, **options):
        self.gh_calls.append(cmd)
        path = cmd[-1]
        if "/issues?state=open" in path:
            assert "--paginate" in cmd and "--slurp" in cmd
            pages = [[{"number": n, "pull_request": {}} for n in range(1, 101)], [{"number": 373}]]
        elif "/pulls?state=open" in path:
            assert "--paginate" in cmd and "--slurp" in cmd
            pages = [[]]
        elif "/issues/373/comments?" in path:
            assert "--paginate" in cmd and "--slurp" in cmd
            self.comment_calls += 1
            comment = {"id": 101, "created_at": "2026-01-01T00:00:01Z"}
            if self.shifted and self.comment_calls > 1:
                comment = {"id": 102, "created_at": "2026-01-01T00:00:02Z"}
            pages = [
                [{"id": n, "created_at": "2026-01-01T00:00:00Z"} for n in range(1, 101)],
                [comment],
            ]
            if self.truncated:
                return CompletedProcess(
                    cmd, 1, stdout=json.dumps(pages[:1]), stderr="page read failed"
                )
        elif "/reactions?" in path:
            assert "--paginate" in cmd and "--slurp" in cmd
            self.reaction_paths.append(path)
            pages = [
                [rxn(n, "+1", "another-user") for n in range(1, 101)],
                [rxn(501, "+1", "hgosalia")] if f"comments/{self.hit_id}/" in path else [],
            ]
        elif "POST" in cmd and any(arg.endswith("/issues/373/comments") for arg in cmd):
            self.posts.append(json.loads(options["input"]))
            return CompletedProcess(cmd, 0, stdout="{}")
        else:
            raise AssertionError(cmd)
        return CompletedProcess(cmd, 0, stdout=json.dumps(pages))


def run_paged(fake):
    state = {"seen": {}, "pending_merges": {}}
    code = None
    with (
        patch.object(cr.subprocess, "run", side_effect=fake),
        patch.object(cr, "load_state", return_value=state),
        patch.object(cr, "save_state") as save,
        redirect_stdout(io.StringIO()),
    ):
        try:
            cr.run()
        except SystemExit as exc:
            code = exc.code
    return code, state, save.called


paged = PagedRead(101)
code, state, saved = run_paged(paged)
check("newest comment and Boss reaction on later pages post once", len(paged.posts), 1)
check(
    "only the actual latest comment's reactions were consulted",
    paged.reaction_paths,
    ["repos/hothsys/x/issues/comments/101/reactions?per_page=100"],
)
check("only the accepted reaction is recorded", set(state["seen"]), {"501"})
check("complete read saves progress", (code, saved), (None, True))

older = PagedRead(100)
run_paged(older)
check("a thumbs-up on comment 100 never clears the actual latest comment", older.posts, [])
shifted = PagedRead(101, shifted=True)
run_paged(shifted)
check("a new latest comment during the scan invalidates the old selection", shifted.posts, [])
partial = PagedRead(100, truncated=True)
code, state, saved = run_paged(partial)
check(
    "a failed later page never uses earlier rows, writes, or marks the reaction seen",
    (code, saved, partial.posts, state["seen"]),
    (1, False, [], {}),
)


class LaterPR(FakeAPI):
    def pages(self, path, key):
        if path.endswith("/pulls?state=open&per_page=100"):
            return [
                [pr_view(n, "untouched", draft=True) for n in range(10, 110)],
                [pr_view(9, self.pr_head)],
            ]
        return super().pages(path, key)

    def __call__(self, path, method="GET", payload=None):
        if path.endswith("/issues/9/reactions"):
            raise AssertionError("pagination must not widen which new rockets authorize a merge")
        if path.endswith("/reactions"):
            return []
        return super().__call__(path, method, payload)


later = LaterPR("aaa111")
state = {"seen": {"99": 1}, "pending_merges": {"9": {"reaction_id": 99, "at": 1, "sha": "aaa111"}}}
with (
    patch.object(cr, "api", side_effect=later),
    patch.object(cr, "api_pages", side_effect=later.pages),
    patch.object(cr.subprocess, "run", return_value=CompletedProcess([], 0, stdout="{}")) as cli,
    patch.object(cr, "load_state", return_value=state),
    patch.object(cr, "save_state"),
    redirect_stdout(io.StringIO()),
):
    cr.run()
check(
    "a previously bound pending merge on a later page still uses the exact SHA",
    cli.call_args.args[0][-2:],
    ["--match-head-commit", "aaa111"],
)
check(
    "the already-bound entry leaves pending only after successful action",
    state["pending_merges"],
    {},
)

if fails:
    sys.exit(1)
print("all react tests passed")
