"""Tests for the tracker-close decision in chief-close-trackers.py. No network."""
import importlib.util, pathlib, sys

root = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("chief_close_trackers", root / ".github/scripts/chief-close-trackers.py")
c = importlib.util.module_from_spec(spec)
spec.loader.exec_module(c)

fails = 0
def check(name, got, want):
    global fails
    if got == want: print("ok  ", name)
    else: print("FAIL", name, got, want); fails += 1

AG = {"mindfazer", "VetchTheSpy"}
def pr(n, state="closed", merged=True, author="mindfazer", repo="hothsys/.github"):
    return {"number": n, "repo": repo, "state": state, "merged": merged, "author": author}
def issue(body="", labels=(), total=0, completed=0):
    return {"body": body, "labels": [{"name": l} for l in labels], "sub_issues_summary": {"total": total, "completed": completed}}
def dec(i, linked): return c.decide(i, "hothsys/.github", linked, AG)[0]

check("bare ref means the PR's own repo", c.part_of_refs("Part of #288", "hothsys/.github"), {("hothsys/.github", 288)})
check("owner/repo ref", c.part_of_refs("Part of hothsys/.github#288 and more", "hothsys/delta"), {("hothsys/.github", 288)})
check("dot-prefixed repo name and a list", c.part_of_refs("Part of hothsys/.github#288, hothsys/sweepr#5.", "x/y"), {("hothsys/.github", 288), ("hothsys/sweepr", 5)})
check("Closes is not Part of", c.part_of_refs("Closes #288", "hothsys/.github"), set())
check("quoted phrase creates no link", c.part_of_refs('skips #93 because no PR ever said "Part of #93".', "hothsys/.github"), set())
check("inline code creates no link", c.part_of_refs("write `Part of #93` in the body", "hothsys/.github"), set())
check("fenced block creates no link", c.part_of_refs("example:\n```\nPart of #93\n```", "hothsys/.github"), set())
check("real ref survives next to a quoted one", c.part_of_refs('Part of #288. Not "Part of #93".', "hothsys/.github"), {("hothsys/.github", 288)})
check("counterpart of is not Part of", c.part_of_refs("the web counterpart of the reusable build workflow from #24.", "hothsys/.github"), set())
check("all merged closes", dec(issue(), [pr(1), pr(2)]), True)
check("a closed-unmerged PR is fine with one merged", dec(issue(), [pr(1), pr(2, merged=False)]), True)
check("an open PR keeps it open", dec(issue(), [pr(1), pr(2, state="open", merged=False)]), False)
check("no merged PR keeps it open", dec(issue(), [pr(1, merged=False)]), False)
check("no linked PR keeps it open", dec(issue(), []), False)
check("human-authored PR keeps it open", dec(issue(), [pr(1, author="hgosalia")]), False)
check("open sub-issues keep it open", dec(issue(total=3, completed=1), [pr(1)]), False)
check("finished sub-issues are fine", dec(issue(total=3, completed=3), [pr(1)]), True)
check("unchecked box outside Action Items keeps it open", dec(issue("- [ ] still to do\n\n## Action Items\n- [ ] x"), [pr(1)]), False)
check("unchecked box inside Action Items is ignored", dec(issue("Text\n\n## Action Items\n- [ ] merge"), [pr(1)]), True)
check("bold Action Items heading is ignored too", dec(issue("Text\n\n**Action Items**\n- [ ] merge"), [pr(1)]), True)
check("no-chief opts out", dec(issue(labels=["no-chief"]), [pr(1)]), False)
check("digest label opts out", dec(issue(labels=["digest"]), [pr(1)]), False)
sys.exit(1 if fails else 0)
