"""Enforce the knob rules from .github/chief-policy.json (#126).

Modes (MODE env, default "pr"):
- pr: run on a pull request. Fails when the PR adds a schedule: trigger to a
  caller workflow that uses hothsys/.github reusables and had none before,
  edits the policy file without an approving review from the owner, or deletes
  the chief-policy caller workflow.
- CLI evaluate-pr / publish-pr: separate read-only evaluation and scoped advisory publication.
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
import binascii
import json
import os
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

# permission_snapshot also imports policy as a direct module, outside the CLI.
if __package__:
    from .gate import PR_POLICY_ADVISORY_CONTEXT, PR_POLICY_REPO
else:
    from gate import PR_POLICY_ADVISORY_CONTEXT, PR_POLICY_REPO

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
    mine = [
        i
        for i in issues
        if (i.get("user") or {}).get("login") == "admiral-worlock[bot]"
        and AUDIT_MARK in (i.get("body") or "")
        and "pull_request" not in i
    ]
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


def _run_legacy():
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


# Exact-head evaluation and immutable GET-only evidence.


_SHA = re.compile(r"[0-9a-f]{40}")
_POLICY = ".github/chief-policy.json"
_CALLER = ".github/workflows/chief-policy.yml"
_DECISIVE = {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}
_FILE_STATES = {"added", "changed", "copied", "modified", "removed", "renamed", "unchanged"}


class EvidenceUnavailable(RuntimeError):
    """Missing, incomplete, or stale evidence must never become a pass."""


@dataclass(frozen=True)
class Revision:
    number: int
    base_repo: str
    base_sha: str
    head_repo: str
    head_sha: str
    changed_files: int


def _sha(value):
    return isinstance(value, str) and _SHA.fullmatch(value) is not None


def revision_for(pr, repo, number, expected_head):
    """Bind a trusted event's request to the live PR and exact head."""
    if not isinstance(pr, dict) or type(number) is not int or number < 1:
        raise EvidenceUnavailable("PR identity is incomplete")
    base, head = pr.get("base"), pr.get("head")
    if not isinstance(base, dict) or not isinstance(head, dict):
        raise EvidenceUnavailable("PR revision is incomplete")
    base_repo, head_repo = base.get("repo"), head.get("repo")
    count = pr.get("changed_files")
    if (
        repo != "hothsys/.github"
        or pr.get("number") != number
        or pr.get("state") != "open"
        or not isinstance(base_repo, dict)
        or base_repo.get("full_name") != repo
        or not isinstance(head_repo, dict)
        or not isinstance(head_repo.get("full_name"), str)
        or not re.fullmatch(r"[\w-]+/[\w.-]+", head_repo["full_name"])
        or not _sha(base.get("sha"))
        or not _sha(expected_head)
        or head.get("sha") != expected_head
    ):
        raise EvidenceUnavailable("PR identity or head is stale or unverified")
    if type(count) is not int or not 0 <= count <= 3000:
        raise EvidenceUnavailable("changed-file coverage is unavailable")
    return Revision(number, repo, base["sha"], head_repo["full_name"], expected_head, count)


def _file_rows(files, changed_files):
    if not isinstance(files, list) or len(files) != changed_files:
        raise EvidenceUnavailable("changed-file read is incomplete")
    index = {}
    for row in files:
        if not isinstance(row, dict):
            raise EvidenceUnavailable("invalid changed-file record")
        path, status = row.get("filename"), row.get("status")
        previous = row.get("previous_filename")
        if (
            not isinstance(path, str)
            or not path
            or path in index
            or not isinstance(status, str)
            or status not in _FILE_STATES
            or (status == "renamed" and (not isinstance(previous, str) or not previous))
        ):
            raise EvidenceUnavailable("invalid or duplicate changed-file record")
        index[path] = row
    return index


def owner_review(reviews, owner, head):
    """Return exact-head owner's latest decisive review, if any."""
    if not isinstance(reviews, list):
        raise EvidenceUnavailable("review read is incomplete")
    verdict = (0, None)
    seen = set()
    for row in reviews:
        if not isinstance(row, dict) or type(row.get("id")) is not int or row["id"] in seen:
            raise EvidenceUnavailable("invalid or duplicate review record")
        seen.add(row["id"])
        user = row.get("user")
        if not isinstance(user, dict) or not isinstance(user.get("login"), str):
            raise EvidenceUnavailable("review author could not be verified")
        state = row.get("state")
        if not isinstance(state, str):
            raise EvidenceUnavailable("review state could not be verified")
        if user["login"].casefold() != owner.casefold() or state not in _DECISIVE:
            continue
        if not _sha(row.get("commit_id")):
            raise EvidenceUnavailable("owner review is not bound to a revision")
        if row["commit_id"] == head:
            # GitHub lists PR reviews in chronological order across pages.
            verdict = (row["id"], state)
    return verdict


def evaluate(revision, files, owner_verdict, read_file):
    """Return fixed findings using file contents as data, never as code.

    read_file(repo, revision, path, expected_blob) must read immutable data,
    enforcing expected_blob when present, or raise EvidenceUnavailable.
    The reader must distinguish verified absence from a failed or incomplete
    read, including for the caller when it is not in the changed-file list.
    """
    index = _file_rows(files, revision.changed_files)
    findings = []
    edited_policy = _POLICY in index or any(
        row.get("previous_filename") == _POLICY for row in index.values()
    )
    if edited_policy and owner_verdict[1] != "APPROVED":
        findings.append("Policy changed without an exact-head owner approval.")
    caller = index.get(_CALLER, {})
    removed = caller.get("status") == "removed" or any(
        row.get("status") == "renamed" and row.get("previous_filename") == _CALLER
        for row in index.values()
    )
    if removed:
        findings.append("The policy caller workflow was removed or renamed.")
    elif not caller:
        contents = read_file(revision.head_repo, revision.head_sha, _CALLER, None)
        if contents is None:
            findings.append("The policy caller workflow is absent from the proposed revision.")
        elif not isinstance(contents, str):
            raise EvidenceUnavailable("policy caller contents are not verified")
    for path, row in index.items():
        if (
            not path.startswith(".github/workflows/")
            or not path.endswith((".yml", ".yaml"))
            or row["status"] in {"removed", "unchanged"}
        ):
            continue
        blob = row.get("sha")
        if not _sha(blob):
            raise EvidenceUnavailable("proposed workflow blob is not verified")
        after = read_file(revision.head_repo, revision.head_sha, path, blob)
        if not isinstance(after, str):
            raise EvidenceUnavailable("proposed workflow contents are unavailable")
        if not uses_chief_reusables(after) or not carries_schedule(after):
            continue
        old_path = row["previous_filename"] if row["status"] == "renamed" else path
        before = read_file(revision.base_repo, revision.base_sha, old_path, None)
        if before is not None and not isinstance(before, str):
            raise EvidenceUnavailable("base workflow contents are not verified")
        if not carries_schedule(before):
            findings.append("A shared workflow caller added a schedule trigger.")
    return findings


def evaluate_live(repo, number, expected_head, owner, read_pr, read_files, read_reviews, read_file):
    """Use only injected reads, and discard results if the live evidence changes."""
    revision = revision_for(read_pr(repo, number), repo, number, expected_head)
    files = read_files(repo, number)
    verdict = owner_review(read_reviews(repo, number), owner, expected_head)
    findings = evaluate(revision, files, verdict, read_file)
    if revision_for(read_pr(repo, number), repo, number, expected_head) != revision:
        raise EvidenceUnavailable("PR revision changed during evaluation")
    if owner_review(read_reviews(repo, number), owner, expected_head) != verdict:
        raise EvidenceUnavailable("owner review changed during evaluation")
    if revision_for(read_pr(repo, number), repo, number, expected_head) != revision:
        raise EvidenceUnavailable("PR revision changed during final review verification")
    return revision, findings


_REPO_PATTERN = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+")
_MAX_FILE = 256 * 1024


def github_get(route, pages=False):
    """The token is inherited by gh, and the evaluator makes GETs only."""
    argv = ["gh", "api", "--hostname", "github.com", "--method", "GET", route]
    if pages:
        argv += ["--paginate", "--slurp"]
    try:
        result = subprocess.run(argv, capture_output=True, timeout=35, check=True)
        return json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, UnicodeError, ValueError):
        raise EvidenceUnavailable("GitHub evidence read did not complete") from None


def _repo(value):
    if not isinstance(value, str) or not _REPO_PATTERN.fullmatch(value):
        raise EvidenceUnavailable("GitHub repository identity was not verified")
    if value.rsplit("/", 1)[-1] in {".", ".."}:
        raise EvidenceUnavailable("GitHub repository identity was not verified")
    return f"repos/{value}"


def _pr(repo, number):
    if type(number) is not int or number < 1:
        raise EvidenceUnavailable("GitHub PR number was not verified")
    return f"{_repo(repo)}/pulls/{number}"


def _pages(response):
    if (
        not isinstance(response, list)
        or not response
        or any(not isinstance(page, list) for page in response)
        or any(len(page) != 100 for page in response[:-1])
        or len(response[-1]) > 100
    ):
        raise EvidenceUnavailable("GitHub evidence pages were incomplete")
    return [row for page in response for row in page]


class PolicyReads:
    """Only complete, immutable tree and blob reads can establish absence or contents."""

    def __init__(self, get=github_get):
        self.get = get
        self.trees = {}
        self.commits = {}

    def v3(self, repo):
        payload = self.get(f"{_repo(repo)}/git/ref/tags/v3")
        ref = payload.get("object") if isinstance(payload, dict) else None
        if not isinstance(ref, dict) or ref.get("type") != "commit" or not _sha(ref.get("sha")):
            raise EvidenceUnavailable("the active v3 commit was not verified")
        return ref["sha"]

    def open_prs(self, repo):
        return _pages(self.get(f"{_repo(repo)}/pulls?state=open&per_page=100", pages=True))

    def run(self, repo, run_id):
        if type(run_id) is not int or run_id < 1:
            raise EvidenceUnavailable("GitHub workflow run number was not verified")
        return self.get(f"{_repo(repo)}/actions/runs/{run_id}")

    def pr(self, repo, number):
        return self.get(_pr(repo, number))

    def files(self, repo, number):
        return _pages(self.get(f"{_pr(repo, number)}/files?per_page=100", pages=True))

    def reviews(self, repo, number):
        return _pages(self.get(f"{_pr(repo, number)}/reviews?per_page=100", pages=True))

    def tree(self, prefix, sha):
        if (prefix, sha) not in self.trees:
            payload = self.get(f"{prefix}/git/trees/{sha}")
            if (
                not isinstance(payload, dict)
                or payload.get("sha") != sha
                or payload.get("truncated") is not False
                or not isinstance(payload.get("tree"), list)
            ):
                raise EvidenceUnavailable("GitHub returned an incomplete commit tree")
            entries = {}
            for row in payload["tree"]:
                name = row.get("path") if isinstance(row, dict) else None
                if not isinstance(name, str) or not name or "/" in name or name in entries:
                    raise EvidenceUnavailable("GitHub returned an ambiguous commit tree")
                entries[name] = row
            self.trees[prefix, sha] = entries
        return self.trees[prefix, sha]

    def file(self, repo, commit, path, expected):
        prefix = _repo(repo)
        if not _sha(commit) or not isinstance(path, str):
            raise EvidenceUnavailable("GitHub file revision was not verified")
        parts = path.split("/")
        if any(part in {"", ".", ".."} or "\x00" in part for part in parts):
            raise EvidenceUnavailable("GitHub file path was not verified")
        if (prefix, commit) not in self.commits:
            payload = self.get(f"{prefix}/git/commits/{commit}")
            root = payload.get("tree") if isinstance(payload, dict) else None
            if (
                not isinstance(root, dict)
                or not _sha(root.get("sha"))
                or payload.get("sha") != commit
            ):
                raise EvidenceUnavailable("GitHub commit tree identity was not verified")
            self.commits[prefix, commit] = root["sha"]
        sha = self.commits[prefix, commit]
        for index, name in enumerate(parts):
            item = self.tree(prefix, sha).get(name)
            if item is None:
                if expected is not None:
                    raise EvidenceUnavailable("GitHub changed-file blob was absent from its commit")
                return None
            sha = item.get("sha")
            if not _sha(sha):
                raise EvidenceUnavailable("GitHub file tree entry had no verified identity")
            if index < len(parts) - 1:
                if item.get("type") != "tree" or item.get("mode") != "040000":
                    raise EvidenceUnavailable("GitHub file path did not traverse regular trees")
            elif item.get("type") != "blob" or item.get("mode") not in {"100644", "100755"}:
                raise EvidenceUnavailable("GitHub policy input was not a regular file")
        if expected is not None and sha != expected:
            raise EvidenceUnavailable("GitHub changed-file blob did not match its commit")
        body = self.get(f"{prefix}/git/blobs/{sha}")
        if (
            not isinstance(body, dict)
            or body.get("sha") != sha
            or body.get("encoding") != "base64"
            or type(body.get("size")) is not int
            or not 0 <= body["size"] <= _MAX_FILE
            or not isinstance(body.get("content"), str)
            or len(body["content"]) > _MAX_FILE * 2
        ):
            raise EvidenceUnavailable("GitHub file blob was incomplete")
        try:
            raw = base64.b64decode(body["content"].replace("\n", ""), validate=True)
            if len(raw) != body["size"]:
                raise EvidenceUnavailable("GitHub file blob had the wrong size")
            return raw.decode("utf-8")
        except (binascii.Error, UnicodeError):
            raise EvidenceUnavailable("GitHub file blob was not valid UTF-8 text") from None


_REVIEW_WORKFLOW = ".github/workflows/chief-gate.yml"


@dataclass(frozen=True)
class Target:
    pr: int
    head: str
    head_repo_id: int


def _positive(value):
    return type(value) is int and value > 0


def _target(pr):
    if not isinstance(pr, dict) or not _positive(pr.get("number")):
        raise EvidenceUnavailable("wake did not identify a pull request")
    head = pr.get("head")
    repo = head.get("repo") if isinstance(head, dict) else None
    if not isinstance(repo, dict) or not _positive(repo.get("id")) or not _sha(head.get("sha")):
        raise EvidenceUnavailable("wake did not identify the exact head repository and commit")
    return Target(pr["number"], head["sha"], repo["id"])


def _base_is_local(pr):
    base = pr.get("base") if isinstance(pr, dict) else None
    repo = base.get("repo") if isinstance(base, dict) else None
    return (
        isinstance(repo, dict)
        and repo.get("full_name") == PR_POLICY_REPO
        and base.get("ref") == "main"
    )


def resolve_wake(event_name, event, read_run, open_prs):
    """Event metadata selects a candidate only; it cannot authorize a verdict."""
    repo = event.get("repository") if isinstance(event, dict) else None
    if not isinstance(repo, dict) or repo.get("full_name") != PR_POLICY_REPO:
        raise EvidenceUnavailable("wake repository was not verified")
    if event_name == "pull_request_target":
        if event.get("action") not in {"opened", "reopened", "synchronize", "ready_for_review"}:
            return None
        pr = event.get("pull_request")
        if not _base_is_local(pr):
            return None
        requested = _target(pr)
        head, repo_id = requested.head, requested.head_repo_id
    elif event_name == "workflow_run":
        notice = event.get("workflow_run")
        if event.get("action") != "completed" or not isinstance(notice, dict):
            return None
        if not _positive(notice.get("id")):
            raise EvidenceUnavailable("review wake run ID was not verified")
        run = read_run(notice["id"])
        target_repo = run.get("repository") if isinstance(run, dict) else None
        if (
            not isinstance(run, dict)
            or run.get("id") != notice["id"]
            or run.get("event") != "pull_request_review"
            or run.get("status") != "completed"
            or run.get("path") != _REVIEW_WORKFLOW
            or not isinstance(target_repo, dict)
            or target_repo.get("full_name") != PR_POLICY_REPO
        ):
            raise EvidenceUnavailable("review wake could not be verified in the owning repository")
        head, source = run.get("head_sha"), run.get("head_repository")
        if not _sha(head) or not isinstance(source, dict) or not _positive(source.get("id")):
            raise EvidenceUnavailable("review wake source was not verified")
        repo_id = source["id"]
        requested = None
    else:
        return None

    candidates = open_prs()
    if not isinstance(candidates, list):
        raise EvidenceUnavailable("open PR lookup was incomplete")
    matches = []
    for pr in candidates:
        if not isinstance(pr, dict) or pr.get("state") != "open":
            raise EvidenceUnavailable("open PR lookup returned an invalid record")
        candidate_head = pr.get("head")
        if not isinstance(candidate_head, dict):
            raise EvidenceUnavailable("open PR lookup returned a missing head")
        if candidate_head.get("sha") == head:
            # A commit status is shared by every PR at this SHA; never publish
            # a fixed context to a commit whose PR association is ambiguous.
            matches.append(pr)
    if len(matches) != 1 or not _base_is_local(matches[0]):
        return None
    target = _target(matches[0])
    if target.head_repo_id != repo_id or (requested is not None and target != requested):
        return None
    if matches[0].get("draft") is not False:
        return None
    return target


OWNER_ID = 6454375
_DESCRIPTIONS = {
    "success": "Policy passed on the verified PR head.",
    "failure": "Policy findings on the verified PR head.",
    "pending": "PR policy evidence is unavailable or changed. No pass was recorded.",
}


def _owner(reviews, head):
    if not isinstance(reviews, list):
        raise EvidenceUnavailable("GitHub review snapshot was incomplete")
    # Keep the login for reporting, but only trust GitHub's numeric owner ID.
    bound = []
    for row in reviews:
        user = row.get("user") if isinstance(row, dict) else None
        ident = user.get("id") if isinstance(user, dict) else None
        if type(ident) is not int or ident < 1:
            raise EvidenceUnavailable("GitHub review author ID was not verified")
        bound.append({**row, "user": {"login": "owner" if ident == OWNER_ID else "other"}})
    return owner_review(bound, "owner", head)


def identity(reads, target):
    raw = reads.pr(PR_POLICY_REPO, target.pr)
    head = raw.get("head") if isinstance(raw, dict) else None
    source = head.get("repo") if isinstance(head, dict) else None
    if not isinstance(source, dict) or source.get("id") != target.head_repo_id:
        raise EvidenceUnavailable("PR head repository identity changed")
    base = raw.get("base")
    if not isinstance(base, dict) or base.get("ref") != "main" or raw.get("draft") is not False:
        raise EvidenceUnavailable("PR target is no longer eligible")
    return revision_for(raw, PR_POLICY_REPO, target.pr, target.head)


def unique(reads, target):
    matches = []
    for pr in reads.open_prs(PR_POLICY_REPO):
        head = pr.get("head") if isinstance(pr, dict) else None
        if not isinstance(head, dict):
            raise EvidenceUnavailable("complete PR identity lookup not available")
        if head.get("sha") == target.head:
            matches.append(pr.get("number"))
    if matches != [target.pr]:
        raise EvidenceUnavailable("commit is no longer associated with just one open PR")


def check(reads, target):
    before = identity(reads, target)
    try:
        verdict = _owner(reads.reviews(PR_POLICY_REPO, target.pr), target.head)
        findings = evaluate(before, reads.files(PR_POLICY_REPO, target.pr), verdict, reads.file)
        if identity(reads, target) != before:
            raise EvidenceUnavailable("base or head changed during policy evaluation")
        if _owner(reads.reviews(PR_POLICY_REPO, target.pr), target.head) != verdict:
            raise EvidenceUnavailable("owner review changed during policy evaluation")
    except EvidenceUnavailable as exc:
        print(f"No pass: {exc}")
        return payload(target, "pending", None, None)
    for finding in findings:
        print(f"Policy finding: {finding}")
    return payload(target, "failure" if findings else "success", asdict(before), list(verdict))


def payload(target, state, revision, review):
    return {"target": asdict(target), "state": state, "revision": revision, "review": review}


def post(target, state):
    body = {
        "context": PR_POLICY_ADVISORY_CONTEXT,
        "state": state,
        "description": _DESCRIPTIONS[state],
    }
    try:
        response = subprocess.run(
            [
                "gh",
                "api",
                "--hostname",
                "github.com",
                "--method",
                "POST",
                f"repos/{PR_POLICY_REPO}/statuses/{target.head}",
                "--input",
                "-",
            ],
            input=json.dumps(body).encode(),
            capture_output=True,
            check=True,
            timeout=25,
        )
        receipt = json.loads(response.stdout)
        if (
            not isinstance(receipt, dict)
            or any(receipt.get(k) != v for k, v in body.items())
            or type(receipt.get("id")) is not int
        ):
            raise ValueError("missing status receipt")
    except (OSError, ValueError, subprocess.SubprocessError):
        raise EvidenceUnavailable(
            "advisory status write was not confirmed; do not replay blindly"
        ) from None


_GATE_FILES = (".github/scripts/chief/gate.py",)


def rollout_ready(reads, local=None):
    """Do not write a status until this exact exclusion is at live v3."""
    if local is None:
        local = {path: Path(path).read_bytes().decode("utf-8") for path in _GATE_FILES}
    tag = reads.v3(PR_POLICY_REPO)
    if not all(reads.file(PR_POLICY_REPO, tag, path, None) == local[path] for path in _GATE_FILES):
        raise EvidenceUnavailable("the advisory gate exclusion is not verified at live v3")
    if reads.v3(PR_POLICY_REPO) != tag:
        raise EvidenceUnavailable("v3 moved during advisory rollout verification")


def publish(reads, target, result, write=post):
    # If the target itself is ambiguous, do not write any status at all.
    unique(reads, target)
    current = identity(reads, target)
    state = result["state"]
    if state not in _DESCRIPTIONS or result["target"] != asdict(target):
        raise EvidenceUnavailable("publisher input did not match the evaluated target")
    if state != "pending":
        # Job output is a wake hint, never a verdict. Verify the result from
        # current immutable evidence using the same GET-only client. A mismatch
        # or newly missing evidence cannot become a pass (or a new fail verdict).
        try:
            fresh = check(reads, target)
            if fresh != result or fresh["revision"] != asdict(current):
                state = "pending"
        except EvidenceUnavailable:
            state = "pending"
    # Re-read identity after rechecking evidence; never target a changed head.
    if identity(reads, target) != current:
        state = "pending"
    unique(reads, target)
    write(target, state)
    return state


def _advisory_target():
    if (
        os.environ.get("GITHUB_REPOSITORY") != PR_POLICY_REPO
        or os.environ.get("GITHUB_REF") != "refs/heads/main"
    ):
        raise EvidenceUnavailable("not a trusted base-branch execution")
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    reads = PolicyReads()
    target = resolve_wake(
        os.environ["GITHUB_EVENT_NAME"],
        event,
        lambda n: reads.run(PR_POLICY_REPO, n),
        lambda: reads.open_prs(PR_POLICY_REPO),
    )
    if target is None:
        print("No uniquely matched eligible policy target.")
    return reads, target


def _evaluate_pr():
    reads, target = _advisory_target()
    if target is None:
        return
    try:
        load_policy(".github/chief-policy.json")
    except (OSError, RuntimeError, ValueError):
        print("Trusted policy file could not be loaded. No pass recorded.")
        result = payload(target, "pending", None, None)
    else:
        result = check(reads, target)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as f:
        print("result=" + json.dumps(result, separators=(",", ":")), file=f)
    print(f"Evaluated PR #{target.pr} at {target.head}: {result['state']}")


def _publish_pr():
    reads, target = _advisory_target()
    if target is None:
        return
    result = json.loads(os.environ["POLICY_RESULT"])
    rollout_ready(reads)
    try:
        load_policy(".github/chief-policy.json")
    except (OSError, RuntimeError, ValueError):
        if isinstance(result, dict) and result.get("target") == asdict(target):
            result = payload(target, "pending", None, None)
        else:
            raise EvidenceUnavailable(
                "publisher input did not match the evaluated target"
            ) from None
    state = publish(reads, target, result)
    print(f"Published advisory status for PR #{target.pr} at {target.head}: {state}")


def run():
    args = sys.argv[1:]
    if not args or args[0] not in {"evaluate-pr", "publish-pr"}:
        return _run_legacy()
    if len(args) != 1:
        raise EvidenceUnavailable("expected one policy mode: evaluate-pr or publish-pr")
    try:
        if args[0] == "evaluate-pr":
            return _evaluate_pr()
        return _publish_pr()
    except (KeyError, ValueError, OSError) as exc:
        raise EvidenceUnavailable("advisory policy evidence was unavailable") from exc
