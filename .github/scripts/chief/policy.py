"""Enforce the knob rules from .github/chief-policy.json (#126).

Modes (MODE env, default "pr"):
- pr: run on a pull request. Fails when the PR adds a schedule: trigger to a
  caller workflow that uses hothsys/.github reusables and had none before,
  edits the policy file without an approving review from the owner, or deletes
  the chief-policy caller workflow.
- audit: compare the Admiral Worlock App's installation permissions against the
  policy's app_permissions and open (or update) one issue on drift.

The policy file is read from the .chief-src checkout at the pinned tag, so
policy and code move together. A reader that meets a policy version it does
not know fails loudly.

Environment: GH_TOKEN, REPO (owner/name). pr mode also takes PR_NUMBER and
BASE_SHA/HEAD_SHA (from the pull_request event). audit mode takes AUDIT_REPO
(defaults to REPO). POLICY overrides the policy file path. OWNER_LOGIN
(default hgosalia). Flag: --dry-run prints findings and never fails or posts.
"""

import base64
import json
import os
import re
import subprocess
import sys

SUPPORTED_VERSION = 1
AUDIT_MARK = "<!-- chief-policy-audit -->"


def gh(args, check=True):
    r = subprocess.run(["gh", *args], capture_output=True, text=True)
    if check and r.returncode != 0:
        cmd_preview = " ".join(args[:3])
        raise RuntimeError(f"gh {cmd_preview}: {r.stderr.strip()[:200]}")
    return r.stdout


def api(path, method="GET", fields=None, paginate=False):
    cmd = ["api", "-X", method, path]
    if paginate:
        cmd.append("--paginate")
    for k, v in (fields or {}).items():
        cmd += ["-f", f"{k}={v}"]
    out = gh(cmd)
    return json.loads(out) if out.strip() else {}


def load_policy(path):
    with open(path) as fh:
        policy = json.load(fh)
    version = policy.get("version")
    if version != SUPPORTED_VERSION:
        raise RuntimeError(
            f"policy version {version!r} is not supported by this reader (knows {SUPPORTED_VERSION}); "
            "update the reader or the file"
        )
    for key in ("labels", "tags", "triggers", "app_permissions", "merge"):
        if key not in policy:
            raise RuntimeError(f"policy file is missing the {key!r} knob")
    return policy


def file_text(repo, path, ref):
    """File content at ref, or None when the file does not exist there."""
    r = subprocess.run(
        ["gh", "api", f"repos/{repo}/contents/{path}?ref={ref}", "-q", ".content"],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        return None
    return base64.b64decode(r.stdout.strip()).decode("utf-8", "replace")


def carries_schedule(text):
    """True when a workflow file has a schedule: trigger (crude but line-anchored)."""
    return bool(re.search(r"(?m)^\s{2,}schedule:\s*$", text or ""))


def uses_chief_reusables(text):
    return "uses: hothsys/.github/" in (text or "")


def check_triggers(repo, n, base, head):
    """New schedule: trigger in a caller workflow that had none. Returns findings."""
    findings = []
    files = api(f"repos/{repo}/pulls/{n}/files?per_page=100", paginate=True) or []
    for f in files:
        path = f.get("filename", "")
        if not (path.startswith(".github/workflows/") and path.endswith((".yml", ".yaml"))):
            continue
        if f.get("status") not in ("added", "modified", "renamed", "changed"):
            continue
        head_text = file_text(repo, path, head)
        if not uses_chief_reusables(head_text) or not carries_schedule(head_text):
            continue
        base_text = file_text(repo, path, base)
        if carries_schedule(base_text):
            continue
        findings.append(
            f"{path} adds a schedule: trigger; callers must not carry one (triggers knob)"
        )
    return findings


def check_policy_edit(repo, n, base, head, owner):
    """Policy file edited without an approving owner review. Returns findings."""
    policy_path = os.environ.get("POLICY_REL", ".github/chief-policy.json")
    files = api(f"repos/{repo}/pulls/{n}/files?per_page=100", paginate=True) or []
    touched = any(
        f.get("filename") == policy_path and f.get("status") != "unchanged" for f in files
    )
    if not touched:
        return []
    reviews = api(f"repos/{repo}/pulls/{n}/reviews?per_page=100", paginate=True) or []
    approved = any(
        (r.get("user") or {}).get("login") == owner and r.get("state") == "APPROVED"
        for r in reviews
    )
    if approved:
        return []
    return [
        f"{policy_path} changed without an approving review from @{owner} (policy file edits need owner review)"
    ]


def check_caller_present(repo, n, head):
    """The chief-policy caller workflow must not be removed. Returns findings."""
    caller = ".github/workflows/chief-policy.yml"
    files = api(f"repos/{repo}/pulls/{n}/files?per_page=100", paginate=True) or []
    removed = any(f.get("filename") == caller and f.get("status") == "removed" for f in files)
    if removed:
        return [f"{caller} is deleted; the required policy check must not be removed"]
    if repo == "hothsys/.github" and file_text(repo, caller, head) is None:
        return [f"{caller} is missing; the required policy check must not be removed"]
    return []


LEVELS = {"read": 1, "write": 2, "admin": 3, "none": 0}


def audit(repo, policy, dry):
    """Compare the App's installation permissions with the policy; one issue on drift."""
    inst = api(f"repos/{repo}/installation")
    held = inst.get("permissions") or {}
    missing = []
    for perm, want in policy["app_permissions"].items():
        have = held.get(perm, "none")
        if LEVELS.get(have, 0) < LEVELS.get(want, 1):
            missing.append(f"{perm}: policy wants {want}, App holds {have}")
    if not missing:
        print("audit: App permissions match the policy")
        return 0
    print("audit: drift: " + "; ".join(missing))
    if dry:
        return 1
    drift_list = "\n- ".join(missing)
    body = (
        f"{AUDIT_MARK}\nThe Admiral Worlock App's installation permissions drifted from "
        f".github/chief-policy.json:\n\n- {drift_list}\n\nFix the App permissions, or amend the "
        "policy with an owner-reviewed PR.\n\n## Action Items\n- [ ] Boss (@hgosalia): restore the "
        "App permissions listed above, or say the policy should change."
    )
    issues = api(f"repos/{repo}/issues?state=open&per_page=100", paginate=True) or []
    mine = [i for i in issues if AUDIT_MARK in (i.get("body") or "") and "pull_request" not in i]
    if mine:
        api(f"repos/{repo}/issues/{mine[0]['number']}", method="PATCH", fields={"body": body})
        print(f"audit: updated issue #{mine[0]['number']}")
    else:
        i = api(
            f"repos/{repo}/issues",
            method="POST",
            fields={"title": "App permission drift from chief-policy.json", "body": body},
        )
        print(f"audit: opened issue #{i.get('number')}")
    return 1


def run():
    dry = "--dry-run" in sys.argv
    repo = os.environ["REPO"]
    policy_path = os.environ.get("POLICY", ".chief-src/.github/chief-policy.json")
    policy = load_policy(policy_path)
    mode = os.environ.get("MODE", "pr")
    if mode == "audit":
        return audit(os.environ.get("AUDIT_REPO", repo), policy, dry)
    n = int(os.environ["PR_NUMBER"])
    base = os.environ["BASE_SHA"]
    head = os.environ["HEAD_SHA"]
    owner = os.environ.get("OWNER_LOGIN", "hgosalia")
    findings = []
    findings += check_triggers(repo, n, base, head)
    findings += check_policy_edit(repo, n, base, head, owner)
    findings += check_caller_present(repo, n, head)
    for f in findings:
        print("FAIL " + f)
    if not findings:
        print(f"PR #{n}: policy checks pass")
    return 1 if findings and not dry else 0


if __name__ == "__main__":
    sys.exit(run())
