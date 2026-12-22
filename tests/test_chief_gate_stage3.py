"""Stage-3 tests (#440): the preserved risk:low Renovate auto-approve path. Exercises decide()
directly with in-memory PR data; no network. Both stages require a verified low-risk dependency head."""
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

GREEN_RUNS = [{"name": "test", "status": "completed", "conclusion": "success"}]

def dep_pr(files, stage, title="bump urllib3 from 1.26.12 to 1.26.20", labels=None, patches=None):
    pr = {"number": 42, "title": title, "body": "", "labels": labels or [],
          "user": {"login": "renovate[bot]"}, "mergeable_state": "clean", "head": {"sha": "f" * 40}, "_verified_dependency_head": "f" * 40,
          "additions": 2, "deletions": 2, "requested_reviewers": [], "assignees": []}
    if patches is None:
        version = "2.0.0" if "2.0.0" in title else "1.26.20"
        patches = [{"filename": f, "patch": '@@ -1 +1 @@\n-"fixture": "1.26.12"\n+"fixture": "' + version + '"'} for f in files]
    pr["_patches"] = patches
    return g.decide(pr, files, [], 0, GREEN_RUNS, [], [], {"stage": stage, "bot": "admiral-worlock[bot]", "approvers": [], "how_to_test": "off"})

PKG = ["package.json", "package-lock.json"]
PKG_PATCHES = [{"filename": "package.json", "patch": "@@ -1 +1 @@\n-x\n+y"}]

# 1. The common case: stage 3 + manifest-only + parsed patch -> auto3 merge.
d = dep_pr(PKG, "3")
check("stage3 manifest patch merges", d["action"], "merge")
check("stage3 flags auto3", d["auto3"], True)
check("bot-low classification", d["risk"], "low")

# 2. A major stays human at stage 3.
d = dep_pr(PKG, "3", title="bump urllib3 from 1.26.12 to 2.0.0")
check("stage3 major waits human", d["action"], "wait")
check("major sets no auto3", d["auto3"], False)

# 3. Manifest plus a source file: normal classification, not the bot-low rule.
d = dep_pr(PKG + ["src/app.js"], "3")
check("mixed diff not auto3", d["auto3"], False)
check("mixed diff waits human at stage 3", d["action"], "wait")

# 4. Unparseable bump: no merge at stage 3.
d = dep_pr(PKG, "3", title="chore(deps): bump the api group", patches=PKG_PATCHES)
check("unparseable bump waits human", d["action"], "wait")

# 5. Held (needs-human): no merge at stage 3.
d = dep_pr(PKG, "3", labels=[{"name": "needs-human"}])
check("held waits human", d["action"], "wait_human")

# 6. Stage 2 keeps verified low-risk patch updates automatic.
d = dep_pr(PKG, "2")
check("stage2 manifest patch merges", d["action"], "merge")
check("stage2 sets no auto3", d["auto3"], False)

# 7. Bump read from the diff when the title has no delta (grouped PR): still auto3 at stage 3.
PATCH_WITH_DELTA = [{"filename": "package.json", "patch": "@@ -40,16 +40,16 @@\n-    \"react\": \"^19.3.1\",\n+    \"react\": \"^19.3.2\","}]
d = dep_pr(PKG, "3", title="chore(deps): bump the api group", patches=PATCH_WITH_DELTA)
check("diff-parsed bump merges", d["action"], "merge")
check("diff-parsed bump is patch", d["bump"], "patch")
check("diff-parsed flags auto3", d["auto3"], True)

# 8. Stage 3 also merges a risk:low non-bot PR (cumulative with stage 2).
pr = {"number": 7, "title": "docs: fix a typo", "body": "", "labels": [],
      "user": {"login": "dev1"}, "mergeable_state": "clean", "head": {"sha": "e" * 40},
      "additions": 1, "deletions": 1, "requested_reviewers": [], "assignees": []}
reviews = [{"state": "APPROVED", "user": {"login": "VetchTheSpy"}, "commit_id": "e" * 40, "author_association": "MEMBER"}]
d = g.decide(pr, ["README.md"], reviews, 0, GREEN_RUNS, [], [], {"stage": "3", "bot": "admiral-worlock[bot]", "approvers": [], "how_to_test": "off"})
check("stage3 human low merges", d["action"], "merge")
check("human low sets no auto3", d["auto3"], False)

# 9. A workflow major needs independent review.
WF = [".github/workflows/deploy.yml"]
d = dep_pr(WF, "3", title="bump actions/checkout from 4 to 5")
check("actions major waits for review", d["action"], "wait")
check("actions major sets no auto3", d["auto3"], False)


# 10. Stage 3 gaps (#713): no CI means no auto-merge, even for docs.
def human(files, runs=GREEN_RUNS, extra=None):
    pr = {"number": 8, "title": "docs: fix", "body": "", "labels": [],
          "user": {"login": "dev1"}, "mergeable_state": "clean", "head": {"sha": "e" * 40},
          "additions": 1, "deletions": 1, "requested_reviewers": [], "assignees": []}
    pr.update(extra or {})
    return g.decide(pr, files, reviews, 0, runs, [], [],
                    {"stage": "3", "bot": "admiral-worlock[bot]", "approvers": []})

check("docs with no CI waits human", human(["docs/guide.md"], runs=[])["action"], "wait_human")
check("nested docs code is not low", human(["src/docs/tool.py"])["risk"], "medium")
check("top-level docs stay low", human(["docs/guide.md"])["risk"], "low")
# collect() passes both names of a rename; the protected old name decides.
renamed = human(["docs/notes.md", ".github/workflows/deploy.yml"])
check("renamed protected file is high", renamed["risk"], "high")
check("renamed protected file waits human", renamed["action"], "wait_human")
unreadable = human(["docs/guide.md"], extra={"_codeowners_unreadable": True})
check("unverified CODEOWNERS is high", unreadable["risk"], "high")
check("unverified CODEOWNERS waits human", unreadable["action"], "wait_human")

print("FAILURES:", fails)
sys.exit(1 if fails else 0)
