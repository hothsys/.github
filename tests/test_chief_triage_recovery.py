"""Offline tests for the malformed-triage case seen on Fotonervic #125."""

import copy
import os
import pathlib
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / ".github/scripts"))
from chief import board, nudge
from chief import triage_recovery as recovery


class API:
    repo = "hothsys/fotonervic"

    def __init__(self):
        self.case = {
            "number": 125,
            "url": "https://api.github.com/repos/hothsys/fotonervic/issues/125",
            "node_id": "I_125",
            "state": "open",
            "locked": False,
            "user": {"login": "VetchTheSpy", "type": "User"},
            "author_association": "COLLABORATOR",
            "assignees": [{"login": "mindfazer"}],
            "labels": [],
            "body": "### Expected Behavior\nRefuse paths outside scanned folders before opening a file.",
        }
        self.assignment = {
            "id": 51,
            "event": "assigned",
            "actor": {"login": recovery.BOT},
            "assignee": {"login": "mindfazer"},
        }
        self.trail = [self.assignment]
        self.comments = []
        self.writes = []
        self.uncertain = False
        self.completed = False
        self.branches = []
        self.pulls = []

    def require_public(self):
        return None

    def get(self, path):
        if path == "issues/125":
            return copy.deepcopy(self.case)
        if path == "actions/runs/102":
            return {
                "id": 102,
                "status": "completed" if self.completed else "in_progress",
                "event": "workflow_dispatch",
                "actor": {"login": recovery.BOT},
                "head_repository": {"full_name": self.repo},
            }
        raise AssertionError(path)

    def rows(self, path):
        rows = {
            "issues?state=open": [self.case, *self.pulls],
            "issues/125/comments": self.comments,
            "issues/125/timeline": self.trail,
            "branches": self.branches,
        }
        return copy.deepcopy(rows[path])

    def comment(self, number, value):
        assert number == 125
        result = {
            "id": 300,
            "user": {"login": recovery.BOT, "type": "Bot"},
            "body": value,
            "created_at": "2026-12-21T12:09:40Z",
            "updated_at": "2026-12-21T12:09:40Z",
        }
        self.comments.append(result)
        self.writes.append("record")
        return copy.deepcopy(result)

    def replace(self, comment, value):
        row = next(c for c in self.comments if c["id"] == comment)
        row["body"] = value
        self.writes.append("replace")
        if self.uncertain:
            raise RuntimeError("response lost after write")
        return copy.deepcopy(row)


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        self.api = API()
        self.backlog = {"I_125"}

    def record(self):
        recovery.fall_back(self.api, 125, 101)

    def claim(self, run=102):
        return recovery.claim_one(self.api, run, self.backlog)

    def test_fallback_is_recorded_once_and_never_signals_ready(self):
        self.record()
        self.record()
        self.assertEqual(self.api.writes, ["record"])
        self.assertEqual(recovery.record(self.api.comments[0]), (125, 51, 101, 0, "pending"))
        self.assertFalse(
            board.has_spec_signal(recovery.graph_view(self.api.case, self.api.comments))
        )

    def test_only_matching_bot_assignment_can_record_fallback(self):
        self.api.assignment["actor"]["login"] = "hgosalia"
        self.record()
        self.assertEqual(self.api.writes, [])

    def test_claim_then_publish_exact_ready_result_without_fake_assignment(self):
        self.record()
        self.assertEqual(self.claim(), (125, 300))
        self.assertIsNone(self.claim(103))
        self.assertIsNone(recovery.verified_claim(self.api, 125, 300, 103, self.backlog))
        self.assertFalse(
            board.has_spec_signal(recovery.graph_view(self.api.case, self.api.comments))
        )
        recovery.finish(
            self.api,
            125,
            300,
            102,
            self.backlog,
            "READY: mindfazer\nEVIDENCE: Refuse paths outside scanned folders",
        )
        self.assertEqual(self.api.writes, ["record", "replace", "replace"])
        self.assertEqual(recovery.record(self.api.comments[0]), (125, 51, 101, 102, "ready"))
        self.assertNotIn("Assigned to", self.api.comments[0]["body"])
        view = recovery.graph_view(self.api.case, self.api.comments)
        self.assertTrue(board.has_spec_signal(view))
        view["number"] = 126
        self.assertFalse(board.has_spec_signal(view))
        self.assertEqual(self.api.case["assignees"], [{"login": "mindfazer"}])
        self.assertIsNone(self.claim(104))

    def test_unverified_model_output_becomes_one_safe_named_question(self):
        self.record()
        self.assertEqual(self.claim(), (125, 300))
        recovery.finish(
            self.api,
            125,
            300,
            102,
            self.backlog,
            "READY: VetchTheSpy\nEVIDENCE: invent it\n@someone else",
        )
        result = self.api.comments[0]["body"]
        self.assertIn("@VetchTheSpy: Can you confirm", result)
        self.assertNotIn("invent it", result)
        self.assertFalse(
            board.has_spec_signal(recovery.graph_view(self.api.case, self.api.comments))
        )
        self.assertIsNone(self.claim(105))

    def test_ambiguous_claim_is_not_spent_twice_and_can_only_be_closed(self):
        self.record()
        self.api.uncertain = True
        with self.assertRaises(RuntimeError):
            self.claim()
        self.api.uncertain = False
        self.assertIsNone(self.claim(103))
        self.assertEqual(len(self.api.writes), 2)
        self.api.completed = True
        self.assertIsNone(self.claim(104))
        self.assertEqual(self.api.writes, ["record", "replace", "replace"])
        self.assertEqual(recovery.record(self.api.comments[0])[-1], "question")

    def test_held_changed_ready_or_already_asked_is_noop(self):
        for case in (
            "ordinary",
            "spoof",
            "changed-owner",
            "changed-then-restored",
            "hold",
            "ready",
            "closed",
            "moved",
            "equivalent-ask",
            "linked",
            "branch-started",
            "pr-opened",
            "manual-lane",
        ):
            with self.subTest(case=case):
                self.setUp()
                if case != "ordinary":
                    self.record()
                if case == "spoof":
                    self.api.comments[0]["user"] = {"login": "lookalike", "type": "Bot"}
                elif case == "changed-owner":
                    self.api.case["assignees"] = [{"login": "VetchTheSpy"}]
                elif case == "changed-then-restored":
                    self.api.trail.append({**self.api.assignment, "id": 52})
                elif case == "hold":
                    self.api.case["labels"] = [{"name": "needs-human"}]
                elif case == "ready":
                    self.api.comments.append(
                        {
                            "id": 301,
                            "user": {"type": "User", "login": "VetchTheSpy"},
                            "body": "Ready to build as scoped.",
                        }
                    )
                elif case == "closed":
                    self.api.case["state"] = "closed"
                elif case == "moved":
                    self.backlog.clear()
                elif case == "equivalent-ask":
                    self.api.comments.append(
                        {
                            "id": 301,
                            "user": {"type": "User", "login": "mindfazer"},
                            "updated_at": "2026-12-21T12:30:00Z",
                            "body": "## Action Items\n- [ ] @VetchTheSpy: Confirm the scope.",
                        }
                    )
                elif case == "linked":
                    self.api.case["body"] += "\nBlocked by #128."
                elif case == "branch-started":
                    self.api.branches.append({"name": "fix/issue-125-safeguard"})
                elif case == "pr-opened":
                    self.api.pulls.append({"body": "Closes #125", "pull_request": {}})
                elif case == "manual-lane":
                    self.api.trail.append(
                        {
                            "event": "project_v2_item_status_changed",
                            "actor": {"type": "User", "login": "hgosalia"},
                        }
                    )
                self.assertIsNone(self.claim())
                self.assertEqual(self.api.writes.count("replace"), 0)

    def test_latest_nonempty_action_items_hold_irrespective_of_receipt_time_or_checkbox(self):
        author = {"type": "User", "login": "mindfazer"}
        for placement, item in (
            ("body", "- [ ] VetchTheSpy: Confirm scope."),
            ("before", "- [ ] VetchTheSpy: Confirm scope."),
            ("after", "VetchTheSpy: Confirm scope."),
        ):
            with self.subTest(placement=placement):
                self.setUp()
                block = f"## Action Items\n{item}"
                if placement == "body":
                    self.api.case["body"] += "\n\n" + block
                if placement == "before":
                    self.api.comments.append(
                        {
                            "id": 299,
                            "user": author,
                            "body": block,
                            "updated_at": "2026-12-21T11:00:00Z",
                        }
                    )
                self.record()
                if placement == "after":
                    self.api.comments.append(
                        {
                            "id": 301,
                            "user": author,
                            "body": block,
                            "updated_at": "2026-12-21T13:00:00Z",
                        }
                    )
                self.api.comments.append({"id": 302, "user": author, "body": "## Action Items"})
                self.assertIsNone(self.claim())
                self.api.comments.append(
                    {"id": 303, "user": author, "body": "## Action Items\nNone."}
                )
                self.assertEqual(self.claim(), (125, 300))

    def test_duplicate_pending_receipts_use_one_claim_and_never_spend_the_other(self):
        self.record()
        duplicate = copy.deepcopy(self.api.comments[0])
        duplicate["id"] = 301
        duplicate["body"] = duplicate["body"].replace("origin=101", "origin=110")
        self.api.comments.append(duplicate)
        self.assertEqual(self.claim(), (125, 300))
        self.assertIsNotNone(recovery.verified_claim(self.api, 125, 300, 102, self.backlog))
        self.assertIsNone(recovery.verified_claim(self.api, 125, 301, 102, self.backlog))
        recovery.finish(self.api, 125, 300, 102, self.backlog, "")
        self.assertEqual(recovery.record(self.api.comments[0])[-1], "question")
        self.assertEqual(recovery.record(self.api.comments[1])[-1], "pending")
        self.assertIsNone(self.claim(103))
        self.assertEqual(self.api.writes, ["record", "replace", "replace"])

    def test_spent_duplicate_overrides_a_lower_pending_receipt_and_mixed_claims_stop(self):
        self.record()
        ri = copy.deepcopy(self.api.comments[0])
        ri["id"] = 301
        ri["body"] = (
            ri["body"]
            .replace("origin=101", "origin=110")
            .replace("claim=0 state=pending", "claim=102 state=claimed")
        )
        self.api.comments.append(ri)
        self.assertIsNone(self.claim(103))
        self.assertIsNotNone(recovery.verified_claim(self.api, 125, 301, 102, self.backlog))
        self.api.comments[0]["body"] = self.api.comments[0]["body"].replace(
            "claim=0 state=pending", "claim=103 state=claimed"
        )
        self.assertIsNone(recovery.verified_claim(self.api, 125, 301, 102, self.backlog))
        self.assertIsNone(self.claim(104))
        self.assertEqual(self.api.writes, ["record"])

    def test_rerun_does_not_pass_pre_model_verification(self):
        env = {
            "GITHUB_REPOSITORY": "hothsys/fotonervic",
            "GITHUB_REPOSITORY_ID": "1234",
            "GITHUB_RUN_ID": "102",
            "GITHUB_RUN_ATTEMPT": "2",
        }
        with (
            patch.dict(os.environ, env),
            patch.object(sys, "argv", ["chief.py", "verify", "125", "300"]),
        ):
            self.assertEqual(recovery.run(), 1)

    def test_sweep_only_runs_model_after_the_claim_and_keeps_write_stage_separate(self):
        root = pathlib.Path(__file__).resolve().parents[1]
        text = (root / ".github/workflows/reusable-chief-sweep.yml").read_text()
        claim_job, backlog_job, post_job = (
            text.split("\n  backlog:")[0],
            *text.split("\n  backlog:")[1].split("\n  backlog-post:"),
        )
        self.assertIn("group: chief-triage-recovery-", claim_job)
        self.assertIn("triage-recovery claim", claim_job)
        self.assertIn("needs: sweep", backlog_job)
        self.assertNotIn("permission-issues: write", backlog_job)
        self.assertLess(
            backlog_job.index("triage-recovery verify"), backlog_job.index('"$prompt" </dev/null')
        )
        self.assertIn("triage-recovery finish", post_job)
        self.assertNotIn("opencode run", post_job)

    def test_backlog_pagination_rejects_changed_lane(self):
        with self.assertRaises(ValueError):
            nudge.next_ready_cursor(f'<{nudge.ready_url("next")}>; rel="next"', lane="Backlog")


if __name__ == "__main__":
    unittest.main()
