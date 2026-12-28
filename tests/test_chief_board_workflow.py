"""Board sync runs once per quarter hour, from the worker only (#713).

The scheduler worker dispatches chief-board.yml at :02/:17/:32/:47. The
workflow used to also carry a GitHub schedule at 7,22,37,52, so the sync
ran twice each quarter hour. Stdlib only, like the rest of tests/: read
the workflow and worker as text.
"""

import os
import re
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")


def read(*parts):
    with open(os.path.join(ROOT, *parts)) as fh:
        return fh.read()


class TestChiefBoardWorkflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = read(".github", "workflows", "chief-board.yml")
        cls.worker = read("worker", "worker.js")
        cls.readme = read("worker", "README.md")

    def test_no_github_schedule_trigger(self):
        self.assertIsNone(re.search(r"^\s+schedule:", self.workflow, re.M))
        self.assertIsNone(re.search(r"^\s+- cron:", self.workflow, re.M))

    def test_manual_dispatch_stays(self):
        self.assertIn("workflow_dispatch:", self.workflow)
        self.assertIn("dry_run:", self.workflow)

    def test_worker_dispatches_board_every_15_minutes(self):
        self.assertIn("BOARD_MINUTES = new Set([2, 17, 32, 47])", self.worker)
        self.assertIn('[".github", "chief-board.yml"]', self.worker)
        self.assertIn("actions/workflows/${file}/dispatches", self.worker)

    def test_readme_does_not_claim_a_schedule_fallback(self):
        self.assertNotIn("stays as a fallback", self.readme)
        self.assertIn("only timer", self.readme)


if __name__ == "__main__":
    unittest.main()
