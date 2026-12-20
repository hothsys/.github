#!/usr/bin/env python3
"""Offline exact-head PR policy fixtures; no API credentials or proposed code execution."""

import base64
import copy
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / ".github/scripts"))
from chief import gate
from chief.policy_advisory_context import CONTEXT, readiness_statuses
from chief.policy_pr import EvidenceUnavailable, evaluate_live
from chief.policy_pr_reads import PolicyReads
from chief.policy_pr_runner import OWNER_ID, check, publish, rollout_ready
from chief.policy_pr_wake import Target, resolve_wake

BASE = "a" * 40
HEAD = "b" * 40
BLOB = "c" * 40
REPO = "hothsys/.github"
FORK = "example/.github"
CALLER = ".github/workflows/chief-policy.yml"
WORKFLOW = ".github/workflows/fixture.yml"
POLICY = ".github/chief-policy.json"
SCHEDULE = "on:\n  schedule:\njobs:\n  checks:\n    uses: hothsys/.github/reusable-test.yml@v3\n"


def review(identity, state, commit=HEAD, login="hgosalia"):
    return {"id": identity, "user": {"login": login}, "state": state, "commit_id": commit}


class ExactPolicy(unittest.TestCase):
    def setUp(self):
        self.pr = {
            "number": 17,
            "state": "open",
            "base": {"repo": {"full_name": REPO}, "sha": BASE},
            "head": {"repo": {"full_name": REPO}, "sha": HEAD},
            "changed_files": 0,
        }
        self.reviews = []
        self.files = []
        self.reads = []
        self.contents = {(REPO, HEAD, CALLER): "existing caller"}

    def read_file(self, repo, sha, path, expected):
        self.reads.append((repo, sha, path, expected))
        val = self.contents.get((repo, sha, path))
        if isinstance(val, Exception):
            raise val
        return val

    def run_policy(self, read_pr=None, read_reviews=None):
        self.pr["changed_files"] = len(self.files)
        return evaluate_live(
            REPO,
            17,
            HEAD,
            "hgosalia",
            read_pr or (lambda *_: self.pr),
            lambda *_: self.files,
            read_reviews or (lambda *_: self.reviews),
            self.read_file,
        )

    def test_same_repo_with_existing_caller(self):
        revision, findings = self.run_policy()
        self.assertEqual((revision.head_repo, revision.head_sha, findings), (REPO, HEAD, []))
        self.assertEqual(self.reads, [(REPO, HEAD, CALLER, None)])

    def test_fork_and_exact_head_blob(self):
        self.pr["head"]["repo"]["full_name"] = FORK
        self.contents[(FORK, HEAD, CALLER)] = "existing caller"
        self.contents[(FORK, HEAD, WORKFLOW)] = SCHEDULE
        self.files = [{"filename": WORKFLOW, "status": "added", "sha": BLOB}]
        revision, findings = self.run_policy()
        self.assertEqual((revision.head_repo, revision.head_sha), (FORK, HEAD))
        self.assertTrue(any("schedule" in finding for finding in findings))
        self.assertIn((FORK, HEAD, WORKFLOW, BLOB), self.reads)
        self.assertIn((REPO, BASE, WORKFLOW, None), self.reads)

    def test_matching_renamed_schedule_is_not_new(self):
        prior = ".github/workflows/previous.yml"
        self.contents[(REPO, BASE, prior)] = SCHEDULE
        self.contents[(REPO, HEAD, WORKFLOW)] = SCHEDULE
        self.files = [
            {"filename": WORKFLOW, "previous_filename": prior, "status": "renamed", "sha": BLOB}
        ]
        self.assertEqual(self.run_policy()[1], [])

    def test_review_update_and_dismissal(self):
        self.files = [{"filename": POLICY, "status": "modified"}]
        self.reviews = [review(77, "APPROVED", BASE), review(90, "APPROVED", login="contributor")]
        self.assertTrue(self.run_policy()[1])
        self.reviews.append(review(2, "APPROVED"))
        self.reviews.append(review(100, "COMMENTED"))
        self.assertEqual(self.run_policy()[1], [])
        self.reviews[2]["state"] = "DISMISSED"
        self.assertTrue(self.run_policy()[1])
        self.reviews.append(review(1, "APPROVED"))
        self.assertEqual(self.run_policy()[1], [])

    def test_review_changes_mid_read(self):
        self.files = [{"filename": POLICY, "status": "modified"}]
        payloads = iter(([review(1, "APPROVED")], [review(1, "DISMISSED")]))
        with self.assertRaisesRegex(EvidenceUnavailable, "review changed"):
            self.run_policy(read_reviews=lambda *_: next(payloads))

    def test_head_moves_mid_read(self):
        def read(*_):
            result = copy.deepcopy(self.pr)
            if self.reads:
                result["head"]["sha"] = "d" * 40
            return result

        with self.assertRaisesRegex(EvidenceUnavailable, "stale"):
            self.run_policy(read_pr=read)

    def test_unreadable_is_not_absent(self):
        self.contents[(REPO, HEAD, CALLER)] = EvidenceUnavailable("API read failed")
        with self.assertRaisesRegex(EvidenceUnavailable, "API read failed"):
            self.run_policy()
        del self.contents[(REPO, HEAD, CALLER)]
        self.assertTrue(self.run_policy()[1])

    def test_malformed_status_fails_closed(self):
        self.files = [{"filename": WORKFLOW, "status": []}]
        with self.assertRaisesRegex(EvidenceUnavailable, "invalid"):
            self.run_policy()

    def test_incomplete_files_read(self):
        def read(*_):
            conflicting = self.pr | {"changed_files": 1}
            return conflicting

        with self.assertRaisesRegex(EvidenceUnavailable, "incomplete"):
            self.run_policy(read_pr=read)


class ImmutableReads(unittest.TestCase):
    def setUp(self):
        root = "d" * 40
        middle = "e" * 40
        last = "f" * 40
        p = "repos/example/.github/git"
        text = "workflow contents"

        def entry(path, sha, kind, mode):
            return dict(path=path, sha=sha, type=kind, mode=mode)

        def tree(sha, *entries):
            return dict(sha=sha, truncated=False, tree=list(entries))

        self.prefix = p
        self.responses = {
            f"{p}/commits/{HEAD}": {"sha": HEAD, "tree": {"sha": root}},
            f"{p}/trees/{root}": tree(root, entry(".github", middle, "tree", "040000")),
            f"{p}/trees/{middle}": tree(middle, entry("workflows", last, "tree", "040000")),
            f"{p}/trees/{last}": tree(last, entry("chief-policy.yml", BLOB, "blob", "100644")),
            f"{p}/blobs/{BLOB}": dict(
                sha=BLOB,
                encoding="base64",
                size=len(text),
                content=base64.b64encode(text.encode()).decode(),
            ),
        }
        self.tree_path = f"{p}/trees/{last}"

    def get(self, path, pages=False):
        if path not in self.responses:
            raise EvidenceUnavailable("mocked unavailable read")
        return self.responses[path]

    def test_exact_regular_blob(self):
        reads = PolicyReads(self.get)
        self.assertEqual(reads.file(FORK, HEAD, CALLER, BLOB), "workflow contents")
        with self.assertRaisesRegex(EvidenceUnavailable, "did not match"):
            reads.file(FORK, HEAD, CALLER, BASE)

    def test_absence_requires_complete_tree(self):
        self.assertIsNone(PolicyReads(self.get).file(FORK, HEAD, WORKFLOW, None))
        with self.assertRaisesRegex(EvidenceUnavailable, "was absent"):
            PolicyReads(self.get).file(FORK, HEAD, WORKFLOW, BLOB)
        self.responses[self.tree_path]["truncated"] = True
        with self.assertRaisesRegex(EvidenceUnavailable, "incomplete"):
            PolicyReads(self.get).file(FORK, HEAD, WORKFLOW, None)

    def test_symlink_is_not_read_as_a_regular_file(self):
        self.responses[self.tree_path]["tree"][0]["mode"] = "120000"
        with self.assertRaisesRegex(EvidenceUnavailable, "not a regular file"):
            PolicyReads(self.get).file(FORK, HEAD, CALLER, BLOB)

    def test_paginated_reviews_keep_order(self):
        first = [review(n, "COMMENTED") for n in range(100)]
        last = [review(101, "APPROVED")]
        path = f"repos/{REPO}/pulls/17/reviews?per_page=100"
        self.responses[path] = [first, last]
        self.assertEqual(PolicyReads(self.get).reviews(REPO, 17), first + last)
        self.responses[path] = [first[:50], last]
        with self.assertRaisesRegex(EvidenceUnavailable, "incomplete"):
            PolicyReads(self.get).reviews(REPO, 17)


class ReviewWake(unittest.TestCase):
    def setUp(self):
        self.pr = {
            "number": 17,
            "state": "open",
            "draft": False,
            "base": {"ref": "main", "repo": {"full_name": REPO}},
            "head": {"sha": HEAD, "repo": {"id": 9, "full_name": FORK}, "ref": "topic"},
        }
        self.event = {
            "repository": {"full_name": REPO},
            "action": "completed",
            "workflow_run": {"id": 7},
        }
        self.run = dict(
            id=7,
            event="pull_request_review",
            status="completed",
            path=".github/workflows/chief-gate.yml",
            repository={"full_name": REPO},
            head_sha=HEAD,
            head_repository={"id": 9},
            pull_requests=[],
        )

    def test_fork_review_wake_ignores_code_and_artifacts(self):
        self.event["workflow_run"]["head_sha"] = BASE
        self.run["conclusion"] = "failure"
        self.assertEqual(
            resolve_wake("workflow_run", self.event, lambda _id: self.run, lambda: [self.pr]),
            Target(17, HEAD, 9),
        )

    def test_fork_repo_must_match_not_branch_name(self):
        self.run["head_repository"]["id"] = 90
        self.assertIsNone(
            resolve_wake("workflow_run", self.event, lambda _id: self.run, lambda: [self.pr])
        )

    def test_two_prs_on_same_commit_have_no_unambiguous_status(self):
        other = copy.deepcopy(self.pr)
        other["number"] = 18
        self.assertIsNone(
            resolve_wake("workflow_run", self.event, lambda _id: self.run, lambda: [self.pr, other])
        )

    def test_unexpected_workflow_run_cannot_select_target(self):
        self.run["path"] = ".github/workflows/unrelated.yml"
        with self.assertRaisesRegex(EvidenceUnavailable, "wake could not be verified"):
            resolve_wake("workflow_run", self.event, lambda _id: self.run, lambda: [self.pr])

    def test_base_side_signal_for_same_repo_head(self):
        self.pr["head"]["repo"]["full_name"] = REPO
        event = {"repository": {"full_name": REPO}, "action": "opened", "pull_request": self.pr}
        self.assertEqual(
            resolve_wake("pull_request_target", event, lambda _id: None, lambda: [self.pr]),
            Target(17, HEAD, 9),
        )


class PublisherBoundary(unittest.TestCase):
    def setUp(self):
        self.target = Target(17, HEAD, 9)
        self.live = {
            "number": 17,
            "state": "open",
            "draft": False,
            "base": {"ref": "main", "repo": {"full_name": REPO}, "sha": BASE},
            "head": {"repo": {"id": 9, "full_name": FORK}, "sha": HEAD},
            "changed_files": 1,
        }
        self.owner = review(2, "APPROVED")
        self.owner["user"]["id"] = OWNER_ID
        self.writes = []
        self.candidates = [self.live]

    def pr(self, *_):
        return self.live

    def open_prs(self, *_):
        return self.candidates

    def reviews(self, *_):
        return [self.owner]

    def files(self, *_):
        return [{"filename": POLICY, "status": "modified"}]

    def file(self, *_):
        return "existing caller"

    def save(self, t, state):
        self.writes.append((t, state))

    def test_fixed_exact_target_pass(self):
        result = check(self, self.target)
        self.assertEqual(result["state"], "success")
        self.assertEqual(publish(self, self.target, result, self.save), "success")
        self.assertEqual(self.writes, [(self.target, "success")])

    def test_dismissed_review_invalidates_pass(self):
        result = check(self, self.target)
        self.owner["state"] = "DISMISSED"
        self.assertEqual(publish(self, self.target, result, self.save), "pending")
        refreshed = check(self, self.target)
        self.assertEqual(publish(self, self.target, refreshed, self.save), "failure")
        self.assertEqual([x[1] for x in self.writes], ["pending", "failure"])

    def test_same_login_without_owner_id_cannot_override(self):
        self.owner["user"]["id"] = 25
        result = check(self, self.target)
        self.assertEqual(result["state"], "failure")

    def test_head_changed_or_ambiguous_never_writes(self):
        result = check(self, self.target)
        self.candidates.append(copy.deepcopy(self.live) | {"number": 18})
        with self.assertRaisesRegex(EvidenceUnavailable, "just one"):
            publish(self, self.target, result, self.save)
        self.candidates.pop()
        self.live["head"]["sha"] = "d" * 40
        with self.assertRaises(EvidenceUnavailable):
            publish(self, self.target, result, self.save)
        self.assertEqual(self.writes, [])

    def test_missing_evidence_cannot_keep_previous_pass(self):
        result = check(self, self.target)

        def broken(*_):
            raise EvidenceUnavailable("mocked evidence outage")

        self.reviews = broken
        self.assertEqual(publish(self, self.target, result, self.save), "pending")
        self.assertEqual(check(self, self.target)["state"], "pending")


class AdvisoryGateBoundary(unittest.TestCase):
    def test_exact_context_does_not_count_as_passing_or_fail_closed_readiness(self):
        for s in ("pending", "failure", "error", "success"):
            with self.subTest(state=s):
                records = [{"id": 1, "context": CONTEXT, "state": s}]
                local = readiness_statuses(REPO, records)
                self.assertEqual(gate.ci_state([], local), "none")
                self.assertEqual(gate.failing_checks([], local), [])
                self.assertEqual(gate.external_check_snapshot([], local), ())

    def test_unrelated_contexts_and_other_repos_keep_existing_behavior(self):
        for state, verdict in [("pending", "pending"), ("failure", "failing")]:
            with self.subTest(state=state):
                other = {"id": 2, "context": CONTEXT + " unrelated", "state": state}
                direct = {"id": 1, "context": CONTEXT, "state": state}
                self.assertEqual(
                    gate.ci_state([], readiness_statuses(REPO, [direct, other])), verdict
                )
                self.assertEqual(
                    gate.ci_state([], readiness_statuses("hothsys/delta", [direct])), verdict
                )

    def test_rollout_requires_live_v3_bytes_even_with_local_workflow_ready(self):
        class Reads:
            def __init__(self):
                self.active = [HEAD, HEAD]
                self.has_exclusion = True

            def v3(self, repo):
                if repo != REPO:
                    raise AssertionError("cross-repository read")
                return self.active.pop(0)

            def file(self, repo, sha, path, expected):
                if repo != REPO or sha != HEAD or expected is not None:
                    raise AssertionError("non-immutable rollout read")
                return "verified" if self.has_exclusion else "without exclusion"

        files = {
            ".github/scripts/chief/gate.py": "verified",
            ".github/scripts/chief/policy_advisory_context.py": "verified",
        }
        rollout_ready(Reads(), files)
        not_deployed = Reads()
        not_deployed.active = [HEAD]
        not_deployed.has_exclusion = False
        with self.assertRaisesRegex(EvidenceUnavailable, "not verified at live v3"):
            rollout_ready(not_deployed, files)
        moving = Reads()
        moving.active = [HEAD, BASE]
        with self.assertRaisesRegex(EvidenceUnavailable, "v3 moved"):
            rollout_ready(moving, files)


if __name__ == "__main__":
    unittest.main()
