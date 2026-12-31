"""Dependabot PRs link to the security audit issue they fix (#812). No network:
the head files are supplied in memory, shaped like the real delta#217/#218 case."""
import importlib.util, json, pathlib, sys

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

# The real delta#217 audit body shape (tar 8.2.1, fixed 8.2.2, package-lock.json)
# and delta#218, which bumped tar to 8.2.3 and was linked by hand.
AUDIT = """<!-- osv-scanner-audit -->
Daily osv-scanner run found known vulnerabilities.

Total 1 package affected by 1 known vulnerability from 1 ecosystem.
1 vulnerability can be fixed.

| OSV URL | CVSS | Ecosystem | Package | Version | Fixed Version | Source |
| --- | --- | --- | --- | --- | --- | --- |
| https://osv.dev/GHSA-h4px-73qx-fmc4 | 2.5 | npm | tar (dev) | 8.2.1 | 8.2.2 | package-lock.json |

---
Next step: bump each package above to its fixed version in the lockfile.
"""
def issue(body=AUDIT, author="github-actions[bot]", number=217, state="open"):
    return {"number": number, "state": state, "body": body, "user": {"login": author}}
def lock(*pairs):
    return json.dumps({"packages": {"": {"name": "app"},
        **{"node_modules/" + n: {"version": v} for n, v in pairs}}})
def verdict(iss, files, base_files=None):
    # Default base: the vulnerable tar from the audit table, so a fixed head
    # counts as this PR crossing the fixed version unless a test says otherwise.
    if base_files is None:
        base_files = {"package-lock.json": lock(("tar", "8.2.1"))}
    return g.audit_fix_verdict(iss, lambda path: files.get(path),
                               lambda path: base_files.get(path))

check("delta case: tar 8.2.3 at head fixes the issue",
      verdict(issue(), {"package-lock.json": lock(("tar", "8.2.3"))}), True)
check("exactly the fixed version fixes it",
      verdict(issue(), {"package-lock.json": lock(("tar", "8.2.2"))}), True)
check("still vulnerable version does not",
      verdict(issue(), {"package-lock.json": lock(("tar", "8.2.1"))}), False)
check("one stale nested copy does not fix it",
      verdict(issue(), {"package-lock.json": json.dumps({"packages": {
          "node_modules/tar": {"version": "8.2.3"},
          "node_modules/x/node_modules/tar": {"version": "8.2.1"}}})}), False)
check("unreadable head file: no verdict",
      verdict(issue(), {"package-lock.json": None}), None)
check("package absent at head: no verdict",
      verdict(issue(), {"package-lock.json": lock(("other", "1.0.0"))}), None)
check("garbage lockfile: no verdict",
      verdict(issue(), {"package-lock.json": "not json"}), None)

TWO = AUDIT.replace(
    "| https://osv.dev/GHSA-h4px-73qx-fmc4 | 2.5 | npm | tar (dev) | 8.2.1 | 8.2.2 | package-lock.json |",
    "| https://osv.dev/a | 5.0 | npm | tar (dev) | 8.2.1 | 8.2.2 | package-lock.json |\n"
    "| https://osv.dev/b | 5.0 | npm | @scope/pkg | 1.0.0 | 1.0.1 | package-lock.json |")
check("partial fix of two packages: no closing line",
      verdict(issue(TWO), {"package-lock.json": lock(("tar", "8.2.3"), ("@scope/pkg", "1.0.0"))}), False)
check("both fixed: closing line",
      verdict(issue(TWO), {"package-lock.json": lock(("tar", "8.2.3"), ("@scope/pkg", "1.0.1"))},
              {"package-lock.json": lock(("tar", "8.2.1"), ("@scope/pkg", "1.0.0"))}), True)
check("one crossed, the other already fixed at base: closing line",
      verdict(issue(TWO), {"package-lock.json": lock(("tar", "8.2.3"), ("@scope/pkg", "1.0.1"))},
              {"package-lock.json": lock(("tar", "8.2.3"), ("@scope/pkg", "1.0.0"))}), True)
check("no fixed version listed: not fixed",
      verdict(issue(AUDIT.replace("| 8.2.2 |", "|  |")),
              {"package-lock.json": lock(("tar", "9.0.0"))}), False)
check("dash fixed version (no fix released): not fixed",
      verdict(issue(AUDIT.replace("| 8.2.2 |", "| -- |")),
              {"package-lock.json": lock(("tar", "9.0.0"))}), False)
check("unrelated PR, already fixed at base: no closing line",
      verdict(issue(), {"package-lock.json": lock(("tar", "8.2.3"), ("vite", "7.0.0"))},
              {"package-lock.json": lock(("tar", "8.2.3"), ("vite", "6.0.0"))}), False)
check("base file unreadable: no verdict",
      verdict(issue(), {"package-lock.json": lock(("tar", "8.2.3"))},
              {"package-lock.json": None}), None)
check("package absent at base: no verdict",
      verdict(issue(), {"package-lock.json": lock(("tar", "8.2.3"))},
              {"package-lock.json": lock(("other", "1.0.0"))}), None)
check("pip requirements pin at fixed version",
      verdict(issue(AUDIT.replace("tar (dev)", "Pillow").replace("package-lock.json", "requirements.txt")
                    .replace("8.2.2", "11.0.0")),
              {"requirements.txt": "pillow==11.0.0\n"},
              {"requirements.txt": "pillow==10.0.0\n"}), True)

check("audit issue matched", g.is_audit_issue(issue()), True)
check("issue from another author not matched", g.is_audit_issue(issue(author="mindfazer")), False)
check("issue without the marker not matched",
      g.is_audit_issue(issue(AUDIT.replace("<!-- osv-scanner-audit -->", ""))), False)
check("closed audit issue not matched", g.is_audit_issue(issue(state="closed")), False)
check("a PR is not an audit issue",
      g.is_audit_issue(dict(issue(), pull_request={"url": "x"})), False)

BODY = "Bumps tar from 8.2.1 to 8.2.3.\n\nDependabot commands follow.\n"
linked = g.audit_link_body(BODY, 217, True)
check("line appended, rest unchanged", linked, BODY.rstrip() + "\n\nCloses #217\n")
check("idempotent", g.audit_link_body(linked, 217, True), linked)
check("restored after Dependabot rewrites the body",
      g.audit_link_body(BODY, 217, True), linked)
check("removed when a later head no longer fixes it",
      "Closes #217" in g.audit_link_body(linked, 217, False), False)
check("unreadable head leaves the body alone",
      g.audit_link_body(linked, 217, None), linked)
check("partial fix adds nothing", g.audit_link_body(BODY, 217, False), BODY)
check("new no-fix finding removes an existing line",
      "Closes #217" in g.audit_link_body(
          linked, 217,
          verdict(issue(AUDIT.replace("| 8.2.2 |", "| -- |")),
                  {"package-lock.json": lock(("tar", "8.2.3"))})), False)
check("unrelated PR removes an existing line",
      "Closes #217" in g.audit_link_body(
          linked, 217,
          verdict(issue(), {"package-lock.json": lock(("tar", "8.2.3"))},
                  {"package-lock.json": lock(("tar", "8.2.3"))})), False)
check("duplicates collapse to one",
      g.audit_link_body(linked + "\nCloses #217\n", 217, True).count("Closes #217"), 1)
check("another issue's closing line is untouched",
      g.audit_link_body(BODY + "\nCloses #99\n", 217, False), BODY + "\nCloses #99\n")
check("empty body", g.audit_link_body("", 217, True), "Closes #217\n")
check("version order", g._version_key("8.2.3") > g._version_key("8.2.2"), True)
check("prerelease below its release", g._version_key("1.0.0-beta") < g._version_key("1.0.0"), True)

sys.exit(1 if fails else 0)
