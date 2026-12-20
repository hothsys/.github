"""Bind GitHub workflow wake data to one live advisory policy target."""

from dataclasses import dataclass

from .policy_pr import EvidenceUnavailable, _sha

_REPO = "hothsys/.github"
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
    return isinstance(repo, dict) and repo.get("full_name") == _REPO and base.get("ref") == "main"


def resolve_wake(event_name, event, read_run, open_prs):
    """Event metadata selects a candidate only; it cannot authorize a verdict."""
    repo = event.get("repository") if isinstance(event, dict) else None
    if not isinstance(repo, dict) or repo.get("full_name") != _REPO:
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
            or target_repo.get("full_name") != _REPO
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
