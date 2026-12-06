"""Tests for the merge-conflict notice decision in chief-conflicts.py. No network."""
import importlib.util, pathlib, sys

root = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("chief_conflicts", root / ".github/scripts/chief-conflicts.py")
c = importlib.util.module_from_spec(spec)
spec.loader.exec_module(c)

fails = 0
def check(name, got, want):
    global fails
    if got == want: print("ok  ", name)
    else: print("FAIL", name, got, want); fails += 1

dirty = {"mergeable": False, "mergeable_state": "dirty"}
check("dirty PR gets a notice", c.wants_notice({"labels": []}, dirty), True)
check("unknown mergeability is skipped", c.wants_notice({"labels": []}, {"mergeable": None, "mergeable_state": "unknown"}), False)
check("clean PR is skipped", c.wants_notice({"labels": []}, {"mergeable": True, "mergeable_state": "clean"}), False)
check("draft is skipped", c.wants_notice({"labels": [], "draft": True}, dirty), False)
check("needs-human is skipped", c.wants_notice({"labels": [{"name": "needs-human"}]}, dirty), False)
bot = "admiral-worlock[bot]"
note = {"user": {"login": bot}, "body": c.MARK % "abc123"}
check("same head is noticed once", c.already_noticed([note], "abc123", bot), True)
check("a new head gets a new notice", c.already_noticed([note], "def456", bot), False)
check("only the bot's marker counts", c.already_noticed([{"user": {"login": "someone"}, "body": c.MARK % "abc123"}], "abc123", bot), False)
check("notice names the author and base", ("@alice" in c.notice_text("alice", "abc123", "main")) and ("`main`" in c.notice_text("alice", "abc123", "main")), True)
sys.exit(1 if fails else 0)
