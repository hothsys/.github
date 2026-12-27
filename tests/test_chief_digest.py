"""Tests for the blocking graph in chief/digest.py. No network."""
import importlib.util, io, json, os, pathlib, sys
from unittest.mock import patch

root = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("chief_digest", root / ".github/scripts/chief/digest.py")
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

# --- No owner, Failing, Sweeps silent (#347) ---
import datetime as _dt
def iso(hours_ago):
    return (d.NOW - _dt.timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")

def fake_api(table):
    def f(path, method="GET", body=None, paginate=True):
        for key, val in table.items():
            if path.startswith(key):
                if isinstance(val, Exception): raise val
                return val
        raise AssertionError("unexpected api call " + path)
    return f

runs = {"workflow_runs": [
    {"name": "Security Audit", "conclusion": "failure", "created_at": iso(3), "html_url": "https://x/run/1"},
    {"name": "Security Audit", "conclusion": "success", "created_at": iso(30), "html_url": "https://x/run/0"},   # older, ignored
    {"name": "Build", "conclusion": "success", "created_at": iso(5), "html_url": "https://x/run/2"},
    {"name": "Build", "conclusion": "failure", "created_at": iso(50), "html_url": "https://x/run/9"},           # older failure, fixed since
    {"name": "Lint", "conclusion": "timed_out", "created_at": iso(7), "html_url": "https://x/run/3"},
    {"name": "admiral-worlock-sweep", "conclusion": "failure", "created_at": iso(1), "html_url": "https://x/run/4"},  # chief workflow, skipped
    {"name": "PR Summary", "conclusion": "failure", "created_at": iso(2), "html_url": "https://x/run/5"},            # skipped
    {"name": "Tests", "conclusion": "cancelled", "created_at": iso(2), "html_url": "https://x/run/6"},              # not a failure
]}
d.api = fake_api({"repos/o/r/actions/runs": [runs], "repos/o/r": [{"default_branch": "main"}]})
got = d.failing_checks("o/r")
check("failing: newest run per workflow decides", sorted(g[0].split(" failed")[0] for g in got), ["Lint", "Security Audit"])
check("failing: run link is kept", sorted(g[1] for g in got), ["https://x/run/1", "https://x/run/3"])
runs2 = {"workflow_runs": [
    {"name": "Build", "conclusion": "failure", "created_at": iso(3), "html_url": "https://x/run/10"},
    {"name": "Build", "conclusion": "failure", "created_at": iso(27), "html_url": "https://x/run/9"},
    {"name": "Build", "conclusion": "success", "created_at": iso(51), "html_url": "https://x/run/8"},
]}
d.api = fake_api({"repos/o/r/actions/runs": [runs2], "repos/o/r": [{"default_branch": "main"}]})
got2 = d.failing_checks("o/r")
check("failing: a repeat failure is an alert", "2 runs in a row" in got2[0][0] and "needs a look" in got2[0][0], True)
check("failing: the alert keeps the newest link", got2[0][1], "https://x/run/10")
d.api = fake_api({"repos/o/r": [{"default_branch": "main"}], "repos/o/r/actions/runs": [{"workflow_runs": []}]})
check("failing: no runs means nothing failing", d.failing_checks("o/r"), [])
d.api = fake_api({"repos/o/r": RuntimeError("boom")})
check("failing: an API error is said, not hidden", len(d.failing_checks("o/r")), 1)
check("failing: the error line names the problem", "could not read" in d.failing_checks("o/r")[0], True)

d.api = fake_api({"repos/o/r/actions/workflows/chief-sweep.yml/runs": [{"workflow_runs": [{"created_at": iso(1)}]}]})
check("sweep: a run 1h ago is fine", d.silent_sweep("o/r"), [])
d.api = fake_api({"repos/o/r/actions/workflows/chief-sweep.yml/runs": [{"workflow_runs": [{"created_at": iso(3.2)}]}]})
check("sweep: 3h+ is silent", d.silent_sweep("o/r"), ["last sweep run was 3h ago"])
d.api = fake_api({"repos/o/r/actions/workflows/chief-sweep.yml/runs": [{"workflow_runs": []}]})
check("sweep: a repo that never ran one is not flagged", d.silent_sweep("o/r"), [])
d.api = fake_api({"repos/o/r/actions/workflows/chief-sweep.yml/runs": RuntimeError("404")})
check("sweep: no sweep workflow is not flagged", d.silent_sweep("o/r"), [])

# compute(): no owner list and the section text
issue = lambda n, t, assignees, age_h, comments=0: {"number": n, "title": t, "body": "", "assignees": assignees, "comments": comments,
    "created_at": iso(age_h), "updated_at": iso(1), "pull_request": None}
issues_api = [issue(73, "Security audit: known vulnerabilities", [], 5), issue(74, "Owned work", [{"login": "mindfazer"}], 5),
              dict(issue(75, "2026-12-05 Factory Digest", [], 30), labels=[{"name": "digest"}]),
              issue(78, "Fix Factory Digest", [], 5),
              dict(issue(76, "Boss decides", [], 5), body="Why.\n\n## Action Items\n- [ ] Boss (@hgosalia): choose"),
              dict(issue(77, "Needs a human", [], 5), labels=[{"name": "needs-human"}])]
d.api = fake_api({"repos/o/r/pulls?state=closed": [], "repos/o/r/pulls?state=open": [], "repos/o/r/issues?state=open": issues_api,
                  "repos/o/r/actions/runs": [runs], "repos/o/r/actions/workflows": [{"workflow_runs": [{"created_at": iso(5)}]}],
                  "repos/o/r": [{"default_branch": "main"}]})
data = d.compute("o/r", "hgosalia", 24)
check("no owner: skips a Boss decision (already under Waiting on you) and the digest issue", data[8], ["#73 Security audit: known vulnerabilities (open 0d)", "#78 Fix Factory Digest (open 0d)"])
check("needs-human issue is under Waiting on you, not No owner", [w for w in data[1] if w.startswith("#77")], ["#77 Needs a human (his decision)"])
text = d.section("o/r", data, "", "hgosalia")
check("section: No owner heading", "No owner:" in text, True)
check("section: no @mention of the Boss (the digest issue is assigned to him)", "@hgosalia" not in text, True)
check("section: keeps its marker so the comment is updated in place", text.startswith("<!-- factory-digest:r -->"), True)
check("section: Waiting on you stays visible", "Waiting on you" in text and "Needs a human" in text, True)
check("section: failing item has a run link", 'href="https://x/run/1"' in text, True)
check("section: sweep silent heading shows when stale", "Sweeps silent: 5h" not in text and "last sweep run was 5h ago" in text, True)
d.api = fake_api({"repos/o/r/pulls?state=closed": [], "repos/o/r/pulls?state=open": [], "repos/o/r/issues?state=open": [issue(74, "Owned", [{"login": "x"}], 5)],
                  "repos/o/r/actions/runs": [{"workflow_runs": []}], "repos/o/r/actions/workflows": [{"workflow_runs": [{"created_at": iso(1)}]}],
                  "repos/o/r": [{"default_branch": "main"}]})
text = d.section("o/r", d.compute("o/r", "hgosalia", 24), "", "hgosalia")
check("section: empty No owner and Failing say none", "No owner: none" in text and "Failing: none" in text, True)
check("section: no Sweeps silent heading when healthy", "Sweeps silent" not in text, True)
# hostile: markup in a title and in a workflow name is escaped
evil = {"workflow_runs": [{"name": "<img src=x onerror=1>", "conclusion": "failure", "created_at": iso(1), "html_url": "https://x/run/7\" onclick=\"1"}]}
d.api = fake_api({"repos/o/r/actions/runs": [evil], "repos/o/r": [{"default_branch": "main"}]})
html_text = d.section("o/r", ([], [], [], [], [], [], [], {}, [], d.failing_checks("o/r"), [], False), "", "hgosalia")
check("hostile: tag in a workflow name is escaped", "<img" not in html_text, True)
check("hostile: quote in a run url cannot open an attribute", 'onclick="1"' not in html_text, True)
# --- Boss item survives later empty blocks (same rule as chief-board.py) ---
BOSS = "Why\n\n## Action Items\n- [ ] Boss (@hgosalia): decide"
check("boss: item stays open after an empty Action Items heading", d.last_action_item_is_boss([BOSS, "agreed\n\nAction items\n"], "hgosalia"), True)
check("boss: item stays open after a comment with no block", d.last_action_item_is_boss([BOSS, "thanks"], "hgosalia"), True)
check("boss: item stays open after an admiral nudge", d.last_action_item_is_boss([BOSS, "<!-- admiral-worlock-nudge -->\nNo activity\n\n## Action Items\n- [ ] Post a status update."], "hgosalia"), True)
check("boss: a later block saying None clears it", d.last_action_item_is_boss([BOSS, "done\n\nAction Items\n- None."], "hgosalia"), False)
check("boss: a later checked item clears it", d.last_action_item_is_boss([BOSS, "x\n\nAction Items\n- [x] Boss (@hgosalia): decide"], "hgosalia"), False)
check("boss: no block anywhere", d.last_action_item_is_boss(["x", "y"], "hgosalia"), False)
# Credit only the served model whose prose passed validation.
def response(text, model=None, reason="stop"):
    choice = {"message": {"content": text}}
    if reason is not None:
        choice["finish_reason"] = reason
    return io.StringIO(json.dumps({"model": model, "choices": [choice]}))

model_env = {"CHIEF_OPENROUTER_KEY": "test-only", "PROSE_MODELS": "a/primary:free,a/fallback:free"}
with patch.dict(os.environ, model_env, clear=True):
    with patch.object(d.prose_opener, "open", side_effect=[
        response("Invented reference #999.", "a/primary:free"),
        response("Nothing needs attention.", "a/served-fallback:free"),
    ]) as mocked:
        written, model = d.prose("No open items.", [], [])
        check("credit: rejected prose advances to a fallback", mocked.call_count, 2)
        check("credit: OpenRouter's served ID wins", model, "a/served-fallback:free")
    with patch.object(d.prose_opener, "open", side_effect=[response(""), response("")]):
        check("credit: no usable response has no model", d.prose("No open items.", [], []), ("", None))

with patch.dict(os.environ, model_env, clear=True):
    cap = "The repository has " + "verified activity " * 22 + "today."
    for label, bad, reason in (
        ("length finish", "This ends in punctuation.", "length"),
        ("missing finish", "This was not confirmed complete.", None),
        ("sentence fragment", "The sweepr digest", "stop"),
        ("ellipsis fragment", "The sweepr digest...", "stop"),
        ("over display cap", cap, "stop"),
        ("over sentence limit", "First sentence. Second sentence. Third sentence.", "stop"),
    ):
        with patch.object(d.prose_opener, "open", side_effect=[response(bad, "a/primary:free", reason), response("")]):
            check(f"prose: omit {label} without credit", d.prose("No open items.", [], []), ("", None))
    with patch.object(d.prose_opener, "open", side_effect=[
        response("The sweepr digest", "a/primary:free"),
        response("No work is waiting. All checks passed.", "a/served-fallback:free"),
    ]):
        check("prose: use a valid fallback as written", d.prose("No open items.", [], []),
              ("No work is waiting. All checks passed.", "a/served-fallback:free"))

# Only a cut-off, empty or failed answer counts against a model's shared health (#774).
with patch.dict(os.environ, {"CHIEF_OPENROUTER_KEY": "test-only", "PROSE_MODELS": "a/primary:free"}, clear=True):
    for label, bad, reason, failures in (
        ("complete but too long", cap, "stop", []),
        ("cut off", "This was cut", "length", [False]),
        ("unconfirmed", "This was not confirmed.", None, [False]),
        ("empty", "", "stop", [False]),
    ):
        with patch.object(d, "RUN_RESULTS", []), patch.object(
            d.prose_opener, "open", return_value=response(bad, "a/primary:free", reason)
        ):
            d.prose("No open items.", [], [])
            check(f"health: {label}", [r["ok"] for r in d.RUN_RESULTS], failures)

empty = ([], [], [], [], [], [], [], {}, [], [], [], False)
check("credit: exact PR Summary footer", d.section("o/r", empty, written, "hgosalia", model).endswith(
    "<sub>Generated by `a/served-fallback:free`</sub>"), True)
check("credit: no prose means no footer", "Generated by" in d.section("o/r", empty, "", "hgosalia", model), False)
check("credit: missing served ID means no footer", "Generated by" in d.section("o/r", empty, written, "hgosalia"), False)
check("credit: malformed served ID is omitted", "Generated by" in d.section("o/r", empty, written, "hgosalia", "bad`id"), False)
# Exhausted PRs stay in the normal Digest, including dependabot.
with patch.dict(os.environ, {'CHIEF_STAGE':'4'}, clear=True):
    matrix = 'hothsys/matrix'
    held = {'number': 42, 'title':'Update dependency', 'draft': False, 'labels':[{'name':'needs-human'}], 'user': {'login':'dependabot[bot]'}}
    d.api = fake_api({'repos/hothsys/matrix/pulls?state=closed': [], 'repos/hothsys/matrix/pulls?state=open': [held],
                      'repos/hothsys/matrix/pulls/42/reviews': [], 'repos/hothsys/matrix/issues?state=open': [],
                      'repos/hothsys/matrix/actions/runs': [{'workflow_runs': []}],
                      'repos/hothsys/matrix/actions/workflows': [{'workflow_runs': []}],
                      'repos/hothsys/matrix': [{'default_branch':'main'}]})
    data = d.compute(matrix, 'hgosalia', 24)
    check('exhausted PR in normal owner waiting list', data[1], ['#42 Update dependency (needs your review)'])
    check('exhausted dependency still in Dependabot bucket', data[5], ['#42 Update dependency'])
    text = d.section(matrix, data, '', 'hgosalia')
    check('Digest renders normal owner and dependency buckets', 'Waiting on you' in text and 'Dependabot' in text and 'No owner action' not in text, True)

# A computed dependency is not evidence that someone can finish the PR now.
repo = "hothsys/delta"
closing = {"number": 145, "title": "Retry removal", "body": "Closes #106",
           "updated_at": iso(1), "labels": [], "user": {"login": "VetchTheSpy"}}
change = {"state": "CHANGES_REQUESTED", "author_association": "MEMBER",
          "user": {"login": "mindfazer"}}
approval = {"state": "APPROVED", "author_association": "MEMBER",
            "user": {"login": "hgosalia"}}
with patch.dict(os.environ, {**model_env, "CHIEF_STAGE": "3", "REPO": repo}, clear=True):
    for case, pr, reviews, expected in (
        ("review hold survives a different approval", closing, [change, approval], "blocked on #146"),
        ("needs-human", dict(closing, labels=[{"name": "needs-human"}]), [], "owner decision needed"),
        ("explicit hold label", dict(closing, labels=[{"name": "do-not-merge"}]), [], "hold label"),
        ("unverified review state", closing, OSError("unavailable reviews"), "review state unverified"),
        ("malformed review response", closing, [{}], "review state unverified"),
        ("unverified labels", dict(closing, labels=None), [], "label state unverified"),
        ("a comment does not clear requested changes", closing, [change, dict(change, state="COMMENTED")], "changes requested"),
        ("same reviewer clears changes", closing, [change, dict(change, state="APPROVED")], ""),
        ("ordinary closing PR", closing, [], ""),
        ("non-closing held PR", dict(closing, body="Part of #106"), [change], "blocked on #146"),
    ):
        d.api = fake_api({f"repos/{repo}/pulls?state=closed": [],
                          f"repos/{repo}/pulls?state=open": [pr],
                          f"repos/{repo}/pulls/145/reviews": reviews,
                          f"repos/{repo}/issues?state=open": [issue(106, "Remove retry", [], 1), issue(146, "First-click failure", [], 1)],
                          f"repos/{repo}/issues/145/comments": [{"author_association": "MEMBER", "user": {"login": "VetchTheSpy"}, "body": "Status: still on hold, blocked on #146."}],
                          f"repos/{repo}/actions/runs": [{"workflow_runs": []}],
                          f"repos/{repo}/actions/workflows": [{"workflow_runs": []}],
                          f"repos/{repo}": [{"default_branch": "main"}]})
        with patch.object(d.prose_opener, "open", return_value=response("Finishing PR #145 is the next step.", "a/primary:free")) as mocked:
            with patch.object(sys, "argv", ["chief.py", "--dry-run"]), patch.object(sys, "stdout", io.StringIO()) as output:
                d.main()
            text = output.getvalue()
        check(f"{case}: dependency stays accurate", "#106</a> blocked by" in text, bool(pr["body"].startswith("Closes")))
        check(f"{case}: prose call", mocked.call_count, 0 if expected else 1)
        check(f"{case}: accurate rendered action", (expected.replace(" #146", " <a") if expected else "Finishing PR") in text, True)
        check(f"{case}: model credit only for accepted prose", "Generated by" in text, not bool(expected))

sys.exit(1 if fails else 0)
