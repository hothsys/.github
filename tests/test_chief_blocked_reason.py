"""Deterministic blocker explanations. No network."""

import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / ".github/scripts"))
from chief import blocked_reason as reason
from chief.board import action_block, boss_line_is_open_item


def issue(entries, deps=(), label=False):
    return reason.issue_source(entries, set(deps), label, action_block, boss_line_is_open_item)


class BlockedReasonTests(unittest.TestCase):
    action = {"body": "## Action Items\n- @hgosalia: choose required or advisory", "url": "source"}

    def test_current_owner_action_is_reused(self):
        self.assertEqual(issue([self.action]), "source")
        self.assertIsNone(issue([self.action, {"body": "## Action Items\nNone"}], label=True))

    def test_insufficient_evidence(self):
        self.assertIsNone(issue([], label=True))
        for action in ("set priority", "decide", ""):
            self.assertIsNone(
                issue([{"body": f"## Action Items\n- @hgosalia: {action}", "url": "source"}])
            )
        self.assertIsNone(
            issue([{"body": "## Action Items\n- [x] @hgosalia: choose rollout", "url": "source"}])
        )

    def test_dependency_note_matches_exact_open_set(self):
        note = {"body": "Waiting on #42. Unblocks when #42 closes.", "url": "note"}
        self.assertEqual(issue([note], (42,)), "note")
        self.assertIsNone(issue([note], (41,)))
        self.assertIsNone(issue([note], (41, 42)))
        self.assertIsNone(issue([note], (42,), label=True))
        self.assertIsNone(issue([], (42,)))

    def test_gate_report_must_be_current_authentic_and_wait_for_merge(self):
        report = {
            "author": {"login": "admiral-worlock", "__typename": "Bot"},
            "url": "gate",
            "body": "<!-- admiral-worlock-gate -->\n\nReady for a human to press Merge.\n\n<sub>Commit abcdef0</sub>",
        }
        self.assertEqual(reason.pr_source([report], "abcdef012345"), "gate")
        self.assertIsNone(reason.pr_source([report], "bcdef0123456"))
        self.assertIsNone(reason.pr_source([report], None))
        self.assertIsNone(
            reason.pr_source(
                [{**report, "author": {"login": "someone-else", "__typename": "User"}}],
                "abcdef012345",
            )
        )
        newer = {
            **report,
            "body": report["body"].replace(
                "Ready for a human to press Merge.", "Waiting for review."
            ),
        }
        self.assertIsNone(reason.pr_source([report, newer], "abcdef012345"))


if __name__ == "__main__":
    unittest.main()
