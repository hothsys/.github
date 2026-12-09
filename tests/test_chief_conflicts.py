"""Tests for chief-conflicts.py (hothsys/.github#378). No network: gh is replaced with a stub."""
import importlib.util, io, json, os, pathlib, sys
from contextlib import redirect_stdout

root = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("chief_conflicts", root / ".github/scripts/chief-conflicts.py")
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
            "head": {"sha": head, "repo": None if repo is None else {"full_name": repo}},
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
def run_main(prs, details, comments_by_issue, cap="5", fail_detail_for=()):
    posted = []
    def fake_gh(args, check=True):
        if "-X" in args:
            posted.append(args[-1])
            return ""
        n = int(args[1].rsplit("/", 1)[1])
        if n in fail_detail_for:
            raise RuntimeError("gh api failed: boom")
        return json.dumps(details[n])
    def fake_api_list(path):
        if "/pulls?" in path: return prs
        return comments_by_issue.get(int(path.split("/")[4]), [])
    old_gh, old_api, old_argv = c.gh, c.api_list, sys.argv
    old_env = dict(os.environ)
    buf = io.StringIO()
    try:
        c.gh, c.api_list = fake_gh, fake_api_list
        sys.argv = ["chief-conflicts.py"]
        os.environ["REPO"] = "o/r"
        os.environ["MAX_NOTICES"] = cap
        with redirect_stdout(buf):
            c.main()
    finally:
        c.gh, c.api_list = old_gh, old_api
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
check("a gh failure mid-run skips that PR and goes on", (len(posted), "#7: error:" in out, "done, 1 notice(s)" in out), (1, True, True))

sys.exit(1 if fails else 0)
