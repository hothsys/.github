"""Tests for the unblock notice: which blockers count, when it is due, and that it posts once. No network."""
import importlib.util, pathlib, sys

root = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("chief_unblock", root / ".github/scripts/chief/unblock.py")
u = importlib.util.module_from_spec(spec)
spec.loader.exec_module(u)
fails = 0
def check(name, a, b):
    global fails
    if a == b: print("ok  ", name)
    else: print("FAIL", name, a, b); fails += 1

R = "hothsys/docucloak"
BOT = "admiral-worlock[bot]"
def issue(body="", assignees=("mindfazer",), state="open", labels=(), pr=False):
    d = {"number": 19, "state": state, "body": body, "assignees": [{"login": a} for a in assignees], "labels": [{"name": l} for l in labels]}
    if pr: d["pull_request"] = {}
    return d
def comment(login, body): return {"user": {"login": login}, "body": body}
def api(table):
    """Fake get(path): table maps 'owner/repo#N' to ('open'|'closed'|'merged'|'closedpr')."""
    def get(path):
        kind, rest = path.split("/", 3)[0], path.split("/", 1)[1]
        parts = rest.split("/")
        ref = "%s/%s#%s" % (parts[0], parts[1], parts[3])
        st = table.get(ref)
        if st is None: return None
        if parts[2] == "issues":
            return {"state": "open" if st == "open" else "closed", **({"pull_request": {}} if st in ("merged", "closedpr") else {})}
        return {"merged": st == "merged"}
    return get

# parsing
check("same-repo bare ref", u.parse_refs("Blocked by: #51", R), ["hothsys/docucloak#51"])
check("cross-repo and list", u.parse_refs("Blocked by: hothsys/matrix#90, #4", R), ["hothsys/docucloak#4", "hothsys/matrix#90"])
for form in ("Blocked by #51", "Depends on: #51", "Depends on #51"):
    check("explicit same-repo form: " + form, u.parse_refs(form, R), ["hothsys/docucloak#51"])
check("colonless prose before a ref is ignored", u.parse_refs("Blocked by another concern #51", R), [])
check("colonless cross-repo ref", u.parse_refs("Blocked by hothsys/matrix#90", R), ["hothsys/matrix#90"])
check("case and bullet", u.parse_refs("- blocked BY: #7", R), ["hothsys/docucloak#7"])
check("newest line wins", u.parse_refs("Blocked by: #1\nblocked by: #2", R), ["hothsys/docucloak#2"])
check("malformed line is ignored", u.parse_refs("Blocked by: the other thing", R), [])
check("prose is not a blocker", u.parse_refs("This is blocked by #5 in some way", R), [])
check("body and assignee comment: comment wins", u.declared_refs(issue("Blocked by: #1"), [comment("mindfazer", "Blocked by: #2")], R), ["hothsys/docucloak#2"])
check("a non-assignee comment is ignored", u.declared_refs(issue("Blocked by: #1"), [comment("someone", "Blocked by: #2")], R), ["hothsys/docucloak#1"])

# who is eligible
check("open assigned issue", u.wants_notice(issue()), True)
check("PR skipped", u.wants_notice(issue(pr=True)), False)
check("unassigned skipped", u.wants_notice(issue(assignees=())), False)
check("closed skipped", u.wants_notice(issue(state="closed")), False)
check("digest skipped", u.wants_notice(issue(labels=["digest"])), False)

# when due
body = "Blocked by: #51"
check("merged PR blocker: due", u.evaluate(R, issue(body), [], [], api({"hothsys/docucloak#51": "merged"}), BOT),
      ("hothsys/docucloak#51", [("hothsys/docucloak#51", "merged")]))
check("closed PR (not merged) says closed", u.evaluate(R, issue(body), [], [], api({"hothsys/docucloak#51": "closedpr"}), BOT)[1],
      [("hothsys/docucloak#51", "closed")])
check("closed issue blocker: due", u.evaluate(R, issue(body), [], [], api({"hothsys/docucloak#51": "closed"}), BOT)[1],
      [("hothsys/docucloak#51", "closed")])
check("an API error body (404) is unknown, not closed", u.blocker_status("a/b#1", lambda p: {"message": "Not Found"}), "unknown")
check("open blocker: not due", u.evaluate(R, issue(body), [], [], api({"hothsys/docucloak#51": "open"}), BOT), None)
check("unreadable blocker: not due", u.evaluate(R, issue(body), [], [], api({}), BOT), None)
two = "Blocked by: #51, #52"
check("two blockers, one open: not due", u.evaluate(R, issue(two), [], [], api({"hothsys/docucloak#51": "merged", "hothsys/docucloak#52": "open"}), BOT), None)
check("two blockers, both done: due once", u.evaluate(R, issue(two), [], [], api({"hothsys/docucloak#51": "merged", "hothsys/docucloak#52": "closed"}), BOT)[0],
      "hothsys/docucloak#51,hothsys/docucloak#52")
check("GitHub relationship counts", u.evaluate(R, issue(""), [], ["hothsys/matrix#90"], api({"hothsys/matrix#90": "closed"}), BOT)[0], "hothsys/matrix#90")
check("no blockers named: nothing", u.evaluate(R, issue("nothing here"), [], [], api({}), BOT), None)

# once per blocker set
key = "hothsys/docucloak#51"
done_c = comment(BOT, u.marker_for(key) + "\nalready told")
check("same set already noticed: skip", u.evaluate(R, issue(body), [done_c], [], api({"hothsys/docucloak#51": "merged"}), BOT), None)
check("marker from another login is not ours", u.evaluate(R, issue(body), [comment("someone", u.MARK % key)], [], api({"hothsys/docucloak#51": "merged"}), BOT) is not None, True)
check("a new blocker set notices again", u.evaluate(R, issue("Blocked by: #53"), [done_c], [], api({"hothsys/docucloak#53": "merged"}), BOT)[0], "hothsys/docucloak#53")

# text
t = u.notice_text(R, 19, ["mindfazer"], [("hothsys/docucloak#51", "merged")])
check("notice sentence", t.splitlines()[1], "hothsys/docucloak#51 merged, hothsys/docucloak#19 is unblocked, @mindfazer.")
check("notice marker is hashed", t.splitlines()[0], u.marker_for("hothsys/docucloak#51"))
check("marker names no blocker", "docucloak#51" in t.splitlines()[0], False)
check("action items name the assignee, not the Boss", "@mindfazer: continue hothsys/docucloak#19." in t and "Boss" not in t and "hgosalia" not in t, True)
check("no em dash", "\u2014" in t, False)
t2 = u.notice_text(R, 19, ["mindfazer", "VetchTheSpy"], [("a/b#1", "merged"), ("a/b#2", "closed")])
check("cross-repo blockers are not named", t2.splitlines()[1], "All blockers are done, hothsys/docucloak#19 is unblocked, @mindfazer, @VetchTheSpy.")
check("cross-repo status is not stated", "merged" in t2 or "a/b" in t2, False)
t3 = u.notice_text(R, 19, ["mindfazer"], [("hothsys/docucloak#51", "merged"), ("hothsys/docucloak#52", "closed")])
check("two same-repo blockers", t3.splitlines()[1], "hothsys/docucloak#51 and hothsys/docucloak#52 are done, hothsys/docucloak#19 is unblocked, @mindfazer.")
sys.exit(1 if fails else 0)
