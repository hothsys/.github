"""Trusted runner for PR policy evaluation and its separate advisory publisher."""

import json
import os
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

from .policy import load_policy
from .policy_advisory_context import CONTEXT
from .policy_advisory_context import POLICY_REPO as REPO
from .policy_pr import EvidenceUnavailable, evaluate, owner_review, revision_for
from .policy_pr_reads import PolicyReads
from .policy_pr_wake import resolve_wake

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
    raw = reads.pr(REPO, target.pr)
    head = raw.get("head") if isinstance(raw, dict) else None
    source = head.get("repo") if isinstance(head, dict) else None
    if not isinstance(source, dict) or source.get("id") != target.head_repo_id:
        raise EvidenceUnavailable("PR head repository identity changed")
    base = raw.get("base")
    if not isinstance(base, dict) or base.get("ref") != "main" or raw.get("draft") is not False:
        raise EvidenceUnavailable("PR target is no longer eligible")
    return revision_for(raw, REPO, target.pr, target.head)


def unique(reads, target):
    matches = []
    for pr in reads.open_prs(REPO):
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
        verdict = _owner(reads.reviews(REPO, target.pr), target.head)
        findings = evaluate(before, reads.files(REPO, target.pr), verdict, reads.file)
        if identity(reads, target) != before:
            raise EvidenceUnavailable("base or head changed during policy evaluation")
        if _owner(reads.reviews(REPO, target.pr), target.head) != verdict:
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
    body = {"context": CONTEXT, "state": state, "description": _DESCRIPTIONS[state]}
    try:
        response = subprocess.run(
            [
                "gh",
                "api",
                "--hostname",
                "github.com",
                "--method",
                "POST",
                f"repos/{REPO}/statuses/{target.head}",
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


_GATE_FILES = (
    ".github/scripts/chief/gate.py",
    ".github/scripts/chief/policy_advisory_context.py",
)


def rollout_ready(reads, local=None):
    """Do not write a status until this exact exclusion is at live v3."""
    if local is None:
        local = {path: Path(path).read_bytes().decode("utf-8") for path in _GATE_FILES}
    tag = reads.v3(REPO)
    if not all(reads.file(REPO, tag, path, None) == local[path] for path in _GATE_FILES):
        raise EvidenceUnavailable("the advisory gate exclusion is not verified at live v3")
    if reads.v3(REPO) != tag:
        raise EvidenceUnavailable("v3 moved during advisory rollout verification")


def publish(reads, target, result, write=post):
    # If the target itself is ambiguous, do not write any status at all.
    unique(reads, target)
    current = identity(reads, target)
    state = result["state"]
    if state not in _DESCRIPTIONS or result["target"] != asdict(target):
        raise EvidenceUnavailable("publisher input did not match the evaluated target")
    if state != "pending":
        try:
            review = _owner(reads.reviews(REPO, target.pr), target.head)
            if list(review) != result["review"] or asdict(current) != result["revision"]:
                state = "pending"
        except EvidenceUnavailable:
            state = "pending"
    # Re-read identity after review confirmation; never publish to a changed head.
    if identity(reads, target) != current:
        state = "pending"
    unique(reads, target)
    write(target, state)
    return state


def main(args):
    if len(args) != 1 or args[0] not in {"evaluate", "publish"}:
        raise EvidenceUnavailable("expected evaluate or publish")
    if (
        os.environ.get("GITHUB_REPOSITORY") != REPO
        or os.environ.get("GITHUB_REF") != "refs/heads/main"
    ):
        raise EvidenceUnavailable("not a trusted base-branch execution")
    event_name = os.environ["GITHUB_EVENT_NAME"]
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    reads = PolicyReads()
    target = resolve_wake(
        event_name, event, lambda n: reads.run(REPO, n), lambda: reads.open_prs(REPO)
    )
    if target is None:
        print("No uniquely matched eligible policy target.")
        return
    if args[0] == "evaluate":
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
    else:
        result = json.loads(os.environ["POLICY_RESULT"])
        rollout_ready(reads)
        state = publish(reads, target, result)
        print(f"Published advisory status for PR #{target.pr} at {target.head}: {state}")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (EvidenceUnavailable, KeyError, ValueError, OSError) as e:
        print(f"Policy evaluation unavailable: {e}", file=sys.stderr)
        sys.exit(1)
