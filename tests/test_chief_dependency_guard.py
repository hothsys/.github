"""Synthetic checks for the dependency approval boundary."""

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / ".github/scripts"))
from chief import gate

head = "a" * 40
previous = "b" * 40
bot = "dependabot[bot]"
admiral = "admiral-worlock[bot]"
pr = {
    "number": 7,
    "head": {"sha": head},
    "commits": 1,
    "user": {"login": bot},
    "title": "bump fixture from 1.0.0 to 1.0.1",
    "mergeable_state": "clean",
}
commit = {
    "sha": head,
    "author": {"login": bot},
    "committer": {"login": "web-flow"},
    "commit": {"verification": {"verified": True}},
}
config = {"stage": "2", "bot": admiral, "approvers": []}
ci = [{"name": "test", "status": "completed", "conclusion": "success"}]
assert gate.verified_dependency_head(pr, [commit]) == head
assert gate.verified_dependency_head(pr, [commit | {"sha": previous}]) is None
assert (
    gate.verified_dependency_head(pr, [commit | {"commit": {"verification": {"verified": False}}}])
    is None
)
assert gate.verified_dependency_head(pr, []) is None
review = {
    "state": "APPROVED",
    "user": {"login": "reviewer-fixture"},
    "commit_id": head,
    "author_association": "MEMBER",
}


def decision(verified, reviews=(), files=("package.json",), **patch):
    data = pr | {"_verified_dependency_head": verified} | patch
    return gate.decide(data, list(files), reviews, 0, ci, [], [], config)


assert decision(head)["action"] == "merge"
assert decision(previous)["action"] == "wait"
assert decision(head, files=("src/fixture.py",))["action"] == "wait"
assert decision(head, files=("package.json", "src/fixture.py"))["action"] == "wait"
assert decision(head, labels=[{"name": "risk:high"}])["action"] == "wait"
assert decision(None, [review])["action"] == "wait_human"
assert decision(None, [review | {"commit_id": previous}])["action"] == "wait"
assert decision(None, [review | {"user": {"login": admiral}}])["action"] == "wait"
print("Dependency merge eligibility and review boundaries passed.")
