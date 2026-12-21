"""Exercise the npm sizing exception without calling GitHub."""

import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "gate", Path(__file__).resolve().parents[1] / ".github/scripts/chief/gate.py"
)
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)

HEAD = "c" * 40
CFG = {"stage": "4", "bot": "admiral-worlock[bot]", "approvers": set(), "agents": set()}
LOCK = {"filename": "package-lock.json", "status": "modified", "changes": 194}
MANIFEST = {
    "filename": "package.json",
    "status": "modified",
    "changes": 4,
    "patch": '@@\n-    "electron": "^45.7.0",\n+    "electron": "^45.8.2",\n'
    '-    "typescript": "^7.0.2",\n+    "typescript": "^7.1.2",',
}
APPROVAL = {
    "state": "APPROVED",
    "user": {"login": "mindfazer"},
    "commit_id": HEAD,
    "author_association": "MEMBER",
}
GREEN = [{"name": "Tests", "status": "completed", "conclusion": "success"}]


def decide(rows=(LOCK, MANIFEST), *, reviews=(APPROVAL,), checks=GREEN, owners=(), **overrides):
    lines = sum(n for row in rows if type(n := row.get("changes")) is int)
    pr = {
        "number": 173,
        "user": {"login": "dependabot[bot]"},
        "head": {"sha": HEAD},
        "_verified_dependency_head": HEAD,
        "_stage4_proven": True,
        "mergeable_state": "clean",
        "additions": lines,
        "deletions": 0,
        "labels": [],
        "_patches": rows,
        **overrides,
    }
    return gate.decide(pr, [row["filename"] for row in rows], reviews, 0, checks, [], owners, CFG)


base = decide()
assert (base["risk"], base["bump"], base["action"], base["lines"], base["files"]) == (
    "low",
    "minor",
    "merge",
    198,
    2,
)
assert decide((LOCK, {**MANIFEST, "changes": 100}))["risk"] == "low"
for rows, overrides in (
    ((LOCK, {**MANIFEST, "changes": 101}), {}),
    (({**LOCK, "changes": 1497}, MANIFEST), {}),
    (({**LOCK, "status": "renamed"}, MANIFEST), {}),
    (({**LOCK, "changes": None}, MANIFEST), {"additions": 198}),
    (({**LOCK, "changes": True}, MANIFEST), {"additions": 198}),
    ((LOCK, LOCK, MANIFEST), {}),
    (({**LOCK, "filename": "yarn.lock"}, MANIFEST), {}),
    ((LOCK, {**MANIFEST, "patch": MANIFEST["patch"].replace("45.8.2", "46.0.0")}), {}),
    ((LOCK, MANIFEST), {"additions": 199}),
    ((LOCK, MANIFEST), {"_verified_dependency_head": "old"}),
    ((LOCK, MANIFEST), {"labels": [{"name": "risk:medium"}]}),
    ((LOCK, MANIFEST), {"owners": ("package-lock.json",)}),
):
    assert decide(rows, **overrides)["risk"] != "low", (rows, overrides)
for overrides in (
    {"reviews": ()},
    {"reviews": ({**APPROVAL, "commit_id": "old"},)},
    {"checks": [{"name": "CodeQL", "status": "completed", "conclusion": "failure"}]},
    {"labels": [{"name": "do-not-merge"}]},
    {"_stage4_proven": False},
):
    assert decide(**overrides)["action"] != "merge", overrides
print("ok: npm-only sizing with existing guardrails")
