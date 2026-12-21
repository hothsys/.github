"""Offline gate fixtures for the narrow Dependabot npm lockfile size exception."""

import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("gate", ROOT / ".github/scripts/chief/gate.py")
gate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gate)
HEAD = "c" * 40
OLD = "d" * 40
CFG = {"stage": "4", "bot": "admiral-worlock[bot]", "approvers": set(), "agents": set()}
GREEN = [{"name": "Tests", "status": "completed", "conclusion": "success"}]
RED = [{"name": "CodeQL", "status": "completed", "conclusion": "failure"}]
APPROVAL = {
    "state": "APPROVED",
    "user": {"login": "mindfazer"},
    "commit_id": HEAD,
    "author_association": "MEMBER",
}
# Delta #173's grouped minor bumps and exact two-file line totals. No live trigger.
MANIFEST = {
    "filename": "package.json",
    "status": "modified",
    "additions": 2,
    "deletions": 2,
    "patch": '@@ -41,14 +41,14 @@\n-    "electron": "^45.7.0",\n'
    '+    "electron": "^45.8.2",\n-    "typescript": "^7.0.2",\n'
    '+    "typescript": "^7.1.2",',
}
LOCK = {"filename": "package-lock.json", "status": "modified", "additions": 106, "deletions": 88}


class NpmLockfileSizing(unittest.TestCase):
    def decide(
        self,
        entries=None,
        *,
        files=None,
        approval=(APPROVAL,),
        checks=GREEN,
        owners=None,
        unresolved=0,
        **pr_changes,
    ):
        if entries is None:
            entries = [LOCK, MANIFEST]
        if files is None:
            files = [entry["filename"] for entry in entries]
        pr = {
            "number": 173,
            "user": {"login": "dependabot[bot]"},
            "head": {"sha": HEAD},
            "_verified_dependency_head": HEAD,
            "labels": [],
            "mergeable_state": "clean",
            "_stage4_proven": True,
            "_patches": entries,
            "additions": sum(entry["additions"] for entry in entries),
            "deletions": sum(entry["deletions"] for entry in entries),
        }
        return gate.decide(
            {**pr, **pr_changes}, files, approval, unresolved, checks, [], owners or [], CFG
        )

    def test_delta_shape_counts_only_manifest_lines_but_retains_two_files(self):
        verdict = self.decide()
        self.assertEqual(
            (verdict["risk"], verdict["bump"], verdict["action"]), ("low", "minor", "merge")
        )
        self.assertIn(
            "4 changed lines for sizing, excluding npm lockfile lines", verdict["risk_reasons"]
        )
        self.assertEqual((verdict["files"], verdict["lines"]), (2, 198))

    def test_patch_only_group_is_eligible(self):
        patch = {**MANIFEST, "patch": '@@\n-"a": "1.2.0",\n+"a": "1.2.1",'}
        verdict = self.decide([LOCK, patch])
        self.assertEqual((verdict["bump"], verdict["action"]), ("patch", "merge"))

    def test_keeps_other_lockfiles_and_non_lock_lines_in_the_limit(self):
        for other in ("yarn.lock", "pnpm-lock.yaml"):
            with self.subTest(other=other):
                beside_npm = {**LOCK, "filename": other}
                self.assertEqual(self.decide([LOCK, MANIFEST, beside_npm])["risk"], "medium")
        for count, risk in ((98, "low"), (99, "medium")):
            with self.subTest(manifest_total=count + 2):
                big_manifest = {**MANIFEST, "additions": count}
                self.assertEqual(self.decide([LOCK, big_manifest])["risk"], risk)

    def test_keeps_existing_file_and_total_size_guards(self):
        more = [
            {**LOCK, "filename": f"nested-{i}/package-lock.json", "additions": 1, "deletions": 1}
            for i in range(9)
        ]
        self.assertEqual(self.decide([LOCK, MANIFEST, *more])["risk"], "medium")
        huge = {**LOCK, "additions": 1409}
        self.assertEqual(self.decide([huge, MANIFEST])["risk"], "high")
        self.assertEqual(self.decide(owners=["package-lock.json"])["risk"], "high")
        self.assertEqual(self.decide(labels=[{"name": "risk:medium"}])["risk"], "medium")

    def test_reclassifies_a_computed_medium_label_without_overriding_the_owner(self):
        label = {"name": "risk:medium"}
        chief = {"event": "labeled", "label": label, "actor": {"login": CFG["bot"]}}
        owner = {**chief, "actor": {"login": "hgosalia"}}
        removed = {**chief, "event": "unlabeled"}
        for history, expected in (
            ([chief], "low"),
            ([chief, removed, owner], "medium"),
            ([chief, removed], "medium"),
            ([], "medium"),
        ):
            with self.subTest(history=history):
                computed = gate.npm_size_medium_label_is_computed(history, CFG["bot"])
                self.assertEqual(
                    self.decide(labels=[label], _npm_size_computed_medium=computed)["risk"],
                    expected,
                )

    def test_declines_unknown_evidence_and_ineligible_authors_or_changes(self):
        major = {**MANIFEST, "patch": MANIFEST["patch"].replace("45.8.2", "46.0.0")}
        unparsed = {**MANIFEST, "patch": None}
        renamed = {**LOCK, "status": "renamed", "previous_filename": "old-package-lock.json"}
        mixed = {**LOCK, "filename": "src/app.ts"}
        for changes in (
            {"entries": [LOCK, major]},
            {"entries": [LOCK, unparsed]},
            {"entries": [renamed, MANIFEST]},
            {"entries": [LOCK, MANIFEST, mixed]},
            {"_verified_dependency_head": OLD},
            {"user": {"login": "renovate[bot]"}},
            {"user": {"login": "mindfazer"}},
            {"additions": 109},
            {"_patches": [LOCK, {"filename": "package.json"}]},
            {"_patches": [{**LOCK, "additions": True}, MANIFEST]},
            {"_patches": [LOCK, LOCK, MANIFEST]},
        ):
            with self.subTest(changes=changes):
                self.assertNotEqual(self.decide(**changes)["risk"], "low")
        non_dependency = self.decide([LOCK, MANIFEST, mixed])
        self.assertIsNone(non_dependency["bump"])

    def test_keeps_existing_exact_approval_ci_hold_and_fresh_evidence_checks(self):
        for changes in (
            {"approval": ()},
            {"approval": ({**APPROVAL, "commit_id": OLD},)},
            {"checks": GREEN + RED},
            {"unresolved": 1},
            {"_stage4_proven": False},
            {"labels": [{"name": "do-not-merge"}]},
            {"labels": [{"name": "needs-human"}]},
        ):
            with self.subTest(changes=changes):
                self.assertNotEqual(self.decide(**changes)["action"], "merge")


if __name__ == "__main__":
    unittest.main()
