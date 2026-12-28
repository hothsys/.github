"""Tests for reading a dependency bump from the diff when the PR title has no single "from A to B"
(grouped dependabot PRs). Majors keep today's handling. No network."""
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

def pj(*pairs):
    """A package.json patch from (name, old, new) triples."""
    out = ["@@ -40,16 +40,16 @@", '     "react": "^19.3.1",']
    out += ['-    "%s": "%s",' % (n, o) for n, o, _ in pairs]
    out += ['+    "%s": "%s",' % (n, w) for n, _, w in pairs]
    return "\n".join(out)
LOCK = {"filename": "package-lock.json", "patch": "@@ -1 +1 @@\n-x\n+y"}
def pkg(*pairs): return [{"filename": "package.json", "patch": pj(*pairs)}, LOCK]

# The real delta#75 package.json patch (four updates, one group).
DELTA75 = """@@ -40,16 +40,16 @@
     "@types/node": "^26.6.11",
     "@types/react": "^19.3.3",
     "@types/react-dom": "^19.3.0",
-    "@vitejs/plugin-react": "^6.3.0",
-    "electron": "^45.5.0",
+    "@vitejs/plugin-react": "^6.3.1",
+    "electron": "^45.6.1",
     "electron-builder": "^26.18.0",
     "electron-vite": "^6.0.0",
     "happy-dom": "^21.0.4",
-    "prettier": "3.10.1",
+    "prettier": "3.10.2",
     "react": "^19.3.1",
     "react-dom": "^19.3.1",
     "typescript": "^7.0.2",
-    "vite": "^8.4.0",
+    "vite": "^8.4.1",
     "vitest": "^5.1.2"
   },
   "overrides": {"""
delta75 = [{"filename": "package-lock.json", "patch": "@@ -1 +1 @@\n-a\n+b"}, {"filename": "package.json", "patch": DELTA75}]

check("delta#75 real diff is a minor bump (electron 45.5 to 45.6)", g.bump_from_patches(delta75), "minor")
check("all patch", g.bump_from_patches(pkg(("vite", "^8.4.0", "^8.4.1"), ("prettier", "3.10.1", "3.10.2"))), "patch")
check("minor wins over patch", g.bump_from_patches(pkg(("a", "^1.2.0", "^1.3.0"), ("b", "^2.0.1", "^2.0.2"))), "minor")
check("one major in the group makes it major", g.bump_from_patches(pkg(("a", "^1.2.0", "^1.2.1"), ("b", "^2.0.1", "^3.0.0"))), "major")
pip = [{"filename": "requirements.txt", "patch": "@@ -5,7 +5,7 @@\n-uv>=0.13.10  # optional\n+uv>=0.13.12  # optional\n-Pillow>=13.0.0\n+Pillow>=13.1.0"}]
check("requirements.txt minor", g.bump_from_patches(pip), "minor")
check("lockfile only: human", g.bump_from_patches([LOCK]), None)
check("dependency added: human", g.bump_from_patches([{"filename": "package.json", "patch": '@@ -1 +1,2 @@\n+    "new": "^1.0.0",'}]), None)
check("dependency removed: human", g.bump_from_patches([{"filename": "package.json", "patch": '@@ -1 +1 @@\n-    "old": "^1.0.0",'}]), None)
check("downgrade: human", g.bump_from_patches(pkg(("a", "^2.0.0", "^1.9.0"))), None)
check("non-version change: human", g.bump_from_patches([{"filename": "package.json", "patch": '@@ -1 +1 @@\n-  "name": "x",\n+  "name": "y",'}]), None)
check("unknown file in the PR: human", g.bump_from_patches(pkg(("a", "^1.0.0", "^1.0.1")) + [{"filename": "src/app.js", "patch": "@@\n-a\n+b"}]), None)
check("missing patch (large diff): human", g.bump_from_patches([{"filename": "package.json", "patch": None}]), None)
check("git url or range with no version: human", g.bump_from_patches(pkg(("a", "github:x/y#v1", "github:x/y#v2"))), None)
check("empty", g.bump_from_patches([]), None)
check("hostile patch text does not crash", g.bump_from_patches([{"filename": "package.json", "patch": "@@\n-\x00" + '"' * 5000 + "\n+" + "a" * 100000}]), None)

# End to end through decide(): a green grouped dependabot PR.
GREEN = [{"name": "test", "status": "completed", "conclusion": "success"}]
cfg = {"stage": "2", "bot": "admiral-worlock[bot]", "approvers": set(), "agents": set()}
def decide(title, entries, ci=GREEN, files=None, reviews=()):
    pr = {"number": 75, "title": title, "user": {"login": "dependabot[bot]"}, "head": {"sha": "e88c490"}, "_verified_dependency_head": "e88c490", "labels": [],
          "additions": 33, "deletions": 33, "mergeable_state": "clean", "_patches": entries}
    return g.decide(pr, files or [e["filename"] for e in entries], reviews, 0, ci, [], [], cfg)
GROUP = "build(deps-dev): bump the minor-and-patch group with 4 updates"
PEER = [{"state": "APPROVED", "user": {"login": "peer"}, "author_association": "MEMBER", "commit_id": "e88c490"}]
d = decide(GROUP, delta75)
check("delta#75: waits for approval", (d["action"], d["bump"], d["risk"]), ("wait", "minor", "low"))
d = decide(GROUP, delta75, reviews=PEER)
check("delta#75: merges after peer approval", (d["action"], d["bump_src"]), ("merge", "diff"))
d = decide(GROUP, pkg(("a", "^1.0.0", "^2.0.0")))
check("grouped with a major: human, as for any major", (d["action"], d["bump"]), ("wait", "major"))
check("major message unchanged", g.next_step_text(d, "2"), "Waiting for independent approval on the latest commit.")
d = decide(GROUP, [LOCK])
check("grouped, unparseable: human", (d["action"], d["bump"]), ("wait", None))
check("unparseable message unchanged", g.next_step_text(d, "2"), "Waiting for independent approval on the latest commit.")
d = decide(GROUP, delta75, ci=[{"name": "test", "status": "completed", "conclusion": "failure"}])
check("grouped minor but CI failing: no merge", d["action"], "wait")
d = decide(GROUP, delta75, files=[".github/workflows/x.yml", "package.json"])
check("grouped minor touching a sensitive path: risk high, human", (d["risk"], d["action"]), ("high", "wait"))
d = decide("chore(deps): update uv requirement from >=0.13.10 to >=0.13.12", pip)
check("single bump comes from the manifest", (d["bump"], d["bump_src"], d["action"]), ("minor", "diff", "wait"))

# Image files (not svg, which can carry script) and .gitignore count as low risk (hothsys/.github#371), but only when nothing else is touched.
def risk(files, lines=27): return g.risk_of(files, lines, [], [])[0]
check("README + logo image + .gitignore: low", risk(["README.md", "logo.png", ".gitignore"]), "low")
check("svg is not low: medium", risk(["README.md", "logo.svg"]), "medium")
check("nested image and .gitignore: low", risk(["static/img/a.jpg", "sub/.gitignore"]), "low")
check("image next to code: medium", risk(["logo.png", "app/main.py"]), "medium")
check("double extension is not an image: medium", risk(["logo.png.py"]), "medium")
check("image under .github stays high", risk([".github/x.png"]), "high")
check("image over the line limit stays medium", risk(["logo.png"], 101), "medium")
check("env-named image stays high", risk(["config/.env.png"]), "high")

# A major dependency bump is risk:high for any author, so only the owner merges it (hothsys/.github#797).
def one(author, entries, title="chore: update", stage="4", body="", proven=True):
    pr = {"number": 1, "title": title, "body": body, "user": {"login": author}, "head": {"sha": "a" * 40},
          "base": {"sha": "b" * 40}, "labels": [], "additions": 2, "deletions": 2, "mergeable_state": "clean",
          "_patches": entries, "_verified_dependency_head": "a" * 40, "_stage4_proven": proven}
    peer = [{"user": {"login": "peer"}, "state": "APPROVED", "commit_id": "a" * 40,
             "author_association": "MEMBER", "submitted_at": "2026-01-01T00:00:00Z"}]
    d = g.decide(pr, [f["filename"] for f in entries], peer, 0, GREEN, [], [], dict(cfg, stage=stage, approvers={"peer"}))
    return d["risk"], d["action"]
FONT = pkg(("@fontsource-variable/josefin-sans", "^5.3.1", "^6.0.0"))
for who in ("dependabot[bot]", "renovate[bot]", "someone"):
    check(f"major by {who}: high, owner merges", one(who, FONT), ("high", "wait_human"))
    check(f"minor by {who} still low or medium, merges", one(who, pkg(("a", "^1.2.0", "^1.3.0")))[1], "merge")
check("major in a group: high", one("dependabot[bot]", pkg(("a", "^1.2.0", "^1.2.1"), ("b", "^2.0.1", "^3.0.0")))[0], "high")
check("major beside another manifest change: high", one("someone", [{"filename": "package.json", "patch": pj(("b", "^2.0.1", "^3.0.0")) + '\n+    "new": "^1.0.0",'}])[0], "high")
check("requirements major: high", one("someone", [{"filename": "requirements.txt", "patch": "@@\n-uv>=1.0\n+uv>=2.0"}])[0], "high")
check("major only stated in a bot title (pyproject): high", one("dependabot[bot]", [{"filename": "pyproject.toml", "patch": "@@\n-x\n+y"}], title="build(deps): bump rich from 13.9.4 to 14.0.0")[0], "high")
check("major only stated in a grouped bot body: high", one("dependabot[bot]", [{"filename": "pyproject.toml", "patch": "@@\n-x\n+y"}], body="Updates `rich` from 13.9.4 to 14.0.0")[0], "high")
check("a person's title is not read", one("someone", [{"filename": "docs/a.md", "patch": "@@\n-x\n+y"}], title="docs: move from 1.0 to 2.0")[0], "low")
check("the project's own version is not a dependency", one("someone", [{"filename": "package.json", "patch": '@@\n-  "version": "0.5.0",\n+  "version": "1.0.0",'}])[0], "medium")

sys.exit(1 if fails else 0)
