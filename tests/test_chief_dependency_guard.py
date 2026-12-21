"""Synthetic checks for the dependency approval boundary."""

import pathlib
import sys
from unittest.mock import patch as mock_patch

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
    entries = [
        {
            "filename": "package.json",
            "patch": '@@ -1 +1 @@\n-"fixture": "1.0.0"\n+"fixture": "1.0.1"',
        }
    ]
    data = pr | {"_verified_dependency_head": verified, "_patches": entries} | patch
    return gate.decide(data, list(files), reviews, 0, ci, [], [], config)


assert decision(head)["action"] == "wait"
assert decision(head, [review])["action"] == "merge"
assert decision(previous, [review])["action"] == "wait_human"
assert decision(previous)["action"] == "wait"
assert decision(head, files=("src/fixture.py",))["action"] == "wait"
assert decision(head, files=("package.json", "src/fixture.py"))["action"] == "wait"
assert decision(head, labels=[{"name": "risk:high"}])["action"] == "wait"
assert decision(None, [review])["action"] == "wait_human"
assert decision(None, [review | {"commit_id": previous}])["action"] == "wait"
assert decision(None, [review | {"user": {"login": admiral}}])["action"] == "wait"
assert (
    gate.verified_dependency_head(pr, [commit | {"author": {"login": "reviewer-fixture"}}]) is None
)
assert (
    gate.verified_dependency_head(pr, [commit | {"committer": {"login": "reviewer-fixture"}}])
    is None
)
assert decision(head, _patches=[])["action"] == "wait"
assert (
    decision(
        head,
        _patches=[
            {
                "filename": "package.json",
                "patch": '@@ -1 +1 @@\n-"fixture": "1.0.0"\n+"fixture": "2.0.0"',
            }
        ],
    )["action"]
    == "wait"
)
with (
    mock_patch.object(gate, "api", return_value=[]),
    mock_patch.object(gate, "gh") as gh,
    mock_patch.object(gate.time, "sleep"),
    mock_patch.object(gate.subprocess, "run") as merge,
):
    merge.return_value.returncode = 0
    labels = {"label_policy": ([], set())}
    gate.apply("fixture/shared", decision(head), "2", False, config | labels)
    merge.assert_not_called()
    gh.assert_not_called()
    gate.apply("fixture/shared", decision(head, [review]), "2", False, config | labels)
    gh.assert_not_called()
    assert merge.call_args.args[0][-2:] == ["--match-head-commit", head]
print("Dependency merge eligibility and review boundaries passed.")
