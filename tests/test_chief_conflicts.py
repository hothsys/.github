"""Tests for chief/conflicts.py (hothsys/.github#378). No network: gh is replaced with a stub."""
import importlib.util, io, json, os, pathlib, sys
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

root = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("chief_conflicts", root / ".github/scripts/chief/conflicts.py")
c = importlib.util.module_from_spec(spec)
spec.loader.exec_module(c)

fails = 0
def check(name, a, b):
    global fails
    if a == b: print("ok  ", name)
    else: print("FAIL", name, a, b); fails += 1

BOT = "admiral-worlock[bot]"
DIRTY = {"mergeable": False, "mergeable_state": "dirty"}

def pr(head="abc123", draft=False, labels=(), repo="o/r", author="dev", number=7, base="main"):
    return {"number": number, "draft": draft,
            "labels": [{"name": l} for l in labels],
            "head": {"sha": head, "ref": "feature-x", "repo": None if repo is None else {"full_name": repo}},
            "base": {"ref": base}, "user": {"login": author}}

# wants_notice: who counts as conflicted
check("conflicted PR wants a notice", c.wants_notice(pr(), DIRTY), True)
check("draft is skipped", c.wants_notice(pr(draft=True), DIRTY), False)
check("no-chief is skipped", c.wants_notice(pr(labels=("no-chief",)), DIRTY), False)
check("needs-human is skipped", c.wants_notice(pr(labels=("needs-human",)), DIRTY), False)
check("mergeable null (not computed yet) is skipped for a later run",
      c.wants_notice(pr(), {"mergeable": None, "mergeable_state": "unknown"}), False)
check("mergeable true is skipped", c.wants_notice(pr(), {"mergeable": True, "mergeable_state": "clean"}), False)
check("conflicted but not dirty (blocked) is skipped",
      c.wants_notice(pr(), {"mergeable": False, "mergeable_state": "blocked"}), False)

# already_noticed: one notice per head commit
noticed = [{"user": {"login": BOT}, "body": c.MARK % "abc123" + "\nThis PR has merge conflicts"}]
check("same head already noticed", c.already_noticed(noticed, "abc123", BOT), True)
check("a push that still conflicts gets one new notice", c.already_noticed(noticed, "def456", BOT), False)
check("someone else quoting the marker is not a notice",
      c.already_noticed([{"user": {"login": "dev"}, "body": c.MARK % "abc123"}], "abc123", BOT), False)

# notice_text
t = c.notice_text("dev", "abc123", "main")
check("notice carries the head marker", (c.MARK % "abc123") in t, True)
check("notice mentions the author and the base branch", "@dev" in t and "`main`" in t, True)
check("notice ends in an Action Items block for the author", "- [ ] @dev: resolve the conflicts." in t, True)

# main() end to end, with gh stubbed
def run_main(prs, details, comments_by_issue, cap="5", fail_detail_for=(), fail_notice_for=()):
    posted = []
    def fake_post(repo, number, body, bot):
        if number in fail_notice_for:
            raise c.NoticeNotConfirmed("POST failed (HTTP 403)")
        posted.append(body)
    def fake_gh(args, check=True):
        n = int(args[1].rsplit("/", 1)[1])
        if n in fail_detail_for:
            raise RuntimeError("gh api failed: boom")
        return json.dumps({**next(p for p in prs if p["number"] == n), "state": "open", **details[n]})
    def fake_api_list(path):
        if "/pulls?" in path: return prs
        return comments_by_issue.get(int(path.split("/")[4]), [])
    old_gh, old_api, old_post, old_argv = c.gh, c.api_list, c.post_notice, sys.argv
    old_env = dict(os.environ)
    buf = io.StringIO()
    try:
        c.gh, c.api_list, c.post_notice = fake_gh, fake_api_list, fake_post
        sys.argv = ["chief.py conflicts"]
        os.environ["REPO"] = "o/r"
        os.environ["MAX_NOTICES"] = cap
        with redirect_stdout(buf):
            c.main()
    finally:
        c.gh, c.api_list, c.post_notice = old_gh, old_api, old_post
        sys.argv = old_argv
        os.environ.clear(); os.environ.update(old_env)
    return posted, buf.getvalue()

p7, p8 = pr(number=7), pr(number=8, head="aaa999")
details = {7: DIRTY, 8: DIRTY}
posted, out = run_main([p7], details, {})
check("a conflicted PR gets one notice", len(posted), 1)
check("the notice carries the head marker", (c.MARK % "abc123") in posted[0], True)
check("the run reports the notice", "done, 1 notice(s)" in out, True)

posted, out = run_main([p7], details, {7: noticed})
check("same head: no second notice", (len(posted), "done, 0 notice(s)" in out), (0, True))

posted, _ = run_main([pr(number=7, head="def456")], details, {7: noticed})
check("a push that still conflicts gets one new notice", len(posted), 1)

posted, _ = run_main([pr(number=7, repo=None)], details, {})
check("a fork PR is skipped before any detail fetch", len(posted), 0)

posted, out = run_main([p7, p8], details, {}, cap="1")
check("MAX_NOTICES caps the run", (len(posted), "done, 1 notice(s)" in out), (1, True))

posted, out = run_main([p7, p8], details, {}, fail_detail_for=(7,))
check("a gh failure mid-run skips that PR and goes on", (len(posted), "#7: conflict notice not confirmed" in out, "done, 1 notice(s)" in out), (1, True, True))

posted, out = run_main([p7, p8], details, {}, fail_notice_for=(7,))
check("a denied notice surfaces and does not stop another PR",
      (len(posted), "#7: conflict notice not confirmed: POST failed (HTTP 403)" in out,
       "done, 1 notice(s); 1 not confirmed" in out), (1, True, True))
posted, out = run_main([p7, p8], details, {7: [{"user": "invalid", "body": "not evidence"}]})
check("malformed dedupe evidence fails closed for only that PR",
      (len(posted), "#7: conflict notice not confirmed" in out), (1, True))

# --- #515: agent-authored conflicted PRs get a rebase attempt, others a notice ---

def run_main_with_rebase(prs, details, comments_by_issue, rebase_results, dry=False):
    posted = []
    calls = []
    def fake_post(repo, number, body, bot):
        posted.append(body)
    def fake_gh(args, check=True):
        n = int(args[1].rsplit("/", 1)[1])
        return json.dumps({**next(p for p in prs if p["number"] == n), "state": "open", **details[n]})
    def fake_api_list(path):
        if "/pulls?" in path: return prs
        return comments_by_issue.get(int(path.split("/")[4]), [])
    def fake_rebase(repo, branch, base, head_sha, run=None):
        calls.append((branch, base, head_sha))
        return rebase_results.get(branch, (True, []))
    old = (c.gh, c.api_list, c.post_notice, c.try_rebase, sys.argv, dict(os.environ))
    buf = io.StringIO()
    try:
        c.gh, c.api_list, c.post_notice, c.try_rebase = fake_gh, fake_api_list, fake_post, fake_rebase
        sys.argv = ["chief.py conflicts"] + (["--dry-run"] if dry else [])
        os.environ["REPO"] = "o/r"
        os.environ["AGENT_LOGINS"] = "mindfazer"
        with redirect_stdout(buf):
            c.main()
    finally:
        c.gh, c.api_list, c.post_notice, c.try_rebase, sys.argv, _e = old
        os.environ.clear(); os.environ.update(_e)
    return posted, buf.getvalue(), calls

agent_pr = pr(number=9, head="fedcba", author="mindfazer")
human_pr = pr(number=10, head="111aaa", author="vetch")

posted, out, calls = run_main_with_rebase([agent_pr], {9: DIRTY}, {}, {}, dry=True)
check("dry run never rebases or posts", (calls, posted), ([], []))
check("dry run reports the planned rebase", "would attempt rebase" in out, True)

posted, out, calls = run_main_with_rebase([agent_pr], {9: DIRTY}, {}, {})
check("agent-authored conflicted PR gets a rebase attempt", len(calls), 1)
check("rebase target is the PR branch and base", calls[0][:2], ("feature-x", "main"))
check("successful rebase posts the rebased comment", "I rebased `feature-x` on `main`" in posted[0], True)
check("rebased comment carries the head marker", (c.MARK % "fedcba") in posted[0], True)
check("rebased comment has no ask", posted[0].rstrip().endswith("None"), True)

posted, out, calls = run_main_with_rebase([agent_pr], {9: DIRTY}, {}, {"feature-x": (False, ["lib/a.py", "lib/b.py"])})
check("failed rebase falls back to the notice", "please rebase or merge `main`" in posted[0], True)
check("failed rebase lists the conflicting files", "- `lib/a.py`" in posted[0] and "- `lib/b.py`" in posted[0], True)

posted, out, calls = run_main_with_rebase([human_pr], {10: DIRTY}, {}, {})
check("non-agent PR gets no rebase attempt", calls, [])
check("non-agent PR gets the plain notice", "please rebase or merge `main`" in posted[0], True)

posted, out, calls = run_main_with_rebase([agent_pr], {9: DIRTY}, {9: [{"user": {"login": BOT}, "body": c.MARK % "fedcba" + "\n..."}]}, {})
check("same head already handled: no second attempt", (len(calls), len(posted)), (0, 0))

# The token is used for the one POST only; proof is bound to author, PR and exact body/head.
body = c.notice_text("dev", "abc123", "main")
receipt = {"id": 34, "user": {"login": BOT, "type": "Bot"}, "body": body,
           "issue_url": "https://api.github.com/repos/o/r/issues/7"}
with patch.dict(os.environ, {"GH_TOKEN": "read-test", c.NOTICE_TOKEN: "write-test"}, clear=True):
    for bad in (
        {**receipt, "issue_url": "https://api.github.com/repos/o/r/issues/8"},
        {**receipt, "body": c.notice_text("dev", "not-the-head", "main")},
        {**receipt, "user": "invalid"},
        {**receipt, "user": {"login": "another[bot]", "type": "Bot"}},
    ):
        check("wrong receipt is rejected", c.verified_notice(bad, "o/r", 7, body, BOT), False)
    with patch.object(c.subprocess, "run", return_value=SimpleNamespace(
        returncode=0, stdout=json.dumps(receipt), stderr=""
    )) as sp, patch.object(c, "api_list") as api:
        c.post_notice("o/r", 7, body, BOT)
        c.gh(["api", "repos/o/r/pulls/7"])
        c.git(["status"])
        envs = [call.kwargs["env"] for call in sp.call_args_list]
        check("only POST sees narrow token", [env["GH_TOKEN"] for env in envs],
              ["write-test", "read-test", "read-test"])
        check("raw notice token never enters any child env", all(c.NOTICE_TOKEN not in env for env in envs), True)
        check("verified response needs no extra read", api.call_count, 0)
    with patch.object(c.subprocess, "run", side_effect=OSError()) as sp, patch.object(c, "api_list", return_value=[receipt]) as api:
        c.post_notice("o/r", 7, body, BOT)
        check("ambiguous write uses one POST and checks live receipt", (sp.call_count, api.call_count), (1, 1))
    with patch.object(c.subprocess, "run", return_value=SimpleNamespace(
        returncode=1, stdout="", stderr="gh: Resource not accessible by integration (HTTP 403)"
    )) as sp, patch.object(c, "api_list") as api:
        try: c.post_notice("o/r", 7, body, BOT)
        except c.NoticeNotConfirmed as exc: check("403 remains visible without fallback", str(exc), "POST failed (HTTP 403)")
        else: check("403 raises", False, True)
        check("403 stays a single narrow POST", (sp.call_count, api.call_count), (1, 0))
with patch.dict(os.environ, {"GH_TOKEN": "read-test"}, clear=True), patch.object(c.subprocess, "run") as sp:
    try: c.post_notice("o/r", 7, body, BOT)
    except c.NoticeNotConfirmed: pass
    else: check("missing narrow token raises", False, True)
    check("missing narrow token makes no write", sp.call_count, 0)
posted, out = run_main([p7], {7: {**DIRTY, "head": {**p7["head"], "sha": "moved"}}}, {})
check("head moved since list: no stale notice", (len(posted), "done, 0 notice(s)" in out), (0, True))

# try_rebase itself, with a fake git runner
class R:
    def __init__(self, rc=0, out=""): self.returncode, self.stdout, self.stderr = rc, out, ""

def fake_git_factory(fail_on=None, unmerged=""):
    def run(args, cwd=None):
        if fail_on and fail_on in args:
            return R(1)
        if args[:3] == ["diff", "--name-only", "--diff-filter=U"]:
            return R(0, unmerged)
        return R(0)
    return run

os.environ["GH_TOKEN"] = "x"
ok, files = c.try_rebase("o/r", "feature-x", "main", "abc123", run=fake_git_factory())
check("clean rebase reports success", (ok, files), (True, []))
ok, files = c.try_rebase("o/r", "feature-x", "main", "abc123", run=fake_git_factory(fail_on="rebase", unmerged="lib/a.py\nlib/b.py\n"))
check("conflicted rebase reports failure with files", (ok, files), (False, ["lib/a.py", "lib/b.py"]))
ok, files = c.try_rebase("o/r", "feature-x", "main", "abc123", run=fake_git_factory(fail_on="clone"))
check("clone failure reports failure without files", (ok, files), (False, []))
ok, files = c.try_rebase("o/r", "feature-x", "main", "abc123", run=fake_git_factory(fail_on="push"))
check("push failure reports failure", ok, False)

print("FAILURES:", fails)
sys.exit(1 if fails else 0)
