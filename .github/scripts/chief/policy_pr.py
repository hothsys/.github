"""Exact-revision policy evaluation over read-only GitHub evidence.

The caller supplies PR metadata, the complete changed-file and review reads,
and an immutable file reader. This module never executes proposed code or
publishes check results. The scheduled permission audit is separate.
"""

import re
from dataclasses import dataclass

from .policy import carries_schedule, uses_chief_reusables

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
