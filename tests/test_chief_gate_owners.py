"""Tests for the gate's warning when an open Action Item names someone who is not the assignee. No network."""
import importlib.util, pathlib, sys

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

ROUTINE = {"hgosalia", "admiral-worlock[bot]", "VetchTheSpy"}
def body(*items): return "### Summary\n\nText.\n\n### Action Items\n" + "\n".join(items) + "\n\n### Notes\n- [ ] @elsewhere do this\n"
def mm(b, assignees=("mindfazer",)): return g.owner_mismatch(b, list(assignees), ROUTINE)

check("owner is the assignee: no warning", mm(body("- [ ] @mindfazer: build it")), [])
check("owner is not the assignee: flagged", mm(body("- [ ] @someone-else: build it")), ["someone-else"])
check("case does not matter", mm(body("- [ ] @MindFazer: build it")), [])
check("maintainer and bot are routine", mm(body("- [ ] @hgosalia: set priority", "- [ ] @admiral-worlock[bot]: triage")), [])
check("reviewer is routine", mm(body("- [ ] @VetchTheSpy: review")), [])
check("a checked item is ignored", mm(body("- [x] @someone-else: done")), [])
check("a plain bullet is ignored", mm(body("- @someone-else: build it")), [])
check("no Action Items block: nothing", mm("Just text with @someone-else"), [])
check("mentions outside the block are ignored", mm(body("- None")), [])
check("only the first mention on a line counts", mm(body("- [ ] @mindfazer: ask @someone-else")), [])
check("two flagged owners, in order, no repeats", mm(body("- [ ] @b: x", "- [ ] @a: y", "- [ ] @b: z")), ["b", "a"])
check("no assignee: nothing to compare", mm(body("- [ ] @someone-else: build it"), ()), [])
check("empty body", mm(None), [])
check("bold heading works", mm("**Action Items**\n- [ ] @x: do"), ["x"])

d = {"why": "waiting for a peer approval on the latest commit", "risk": "low", "risk_reasons": [], "files": 1, "lines": 2,
     "approved_by": [], "ci": "passing", "head": "abcdef123", "action": "wait", "assignees": ["mindfazer"], "owner_mismatch": ["someone-else"]}
rb = g.report_body(d, "1")
check("report warns and does not @mention the flagged person", "@someone-else" not in rb and "names someone-else" in rb, True)
d["owner_mismatch"] = []
check("report has no warning when clean", "Warning" in g.report_body(d, "1"), False)

sys.exit(1 if fails else 0)
