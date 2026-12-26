"""Worker deploys only from main (#713).

A manual dispatch can be started from any branch in the Actions tab.
Without a ref guard, that dispatch would check out and deploy the
unmerged worker code on that branch. The deploy job must therefore
run only when the triggering ref is main, for pushes and dispatches
alike. Stdlib only, like the rest of tests/: read the workflow and
README as text.
"""

import os
import re
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")


def read(*parts):
    with open(os.path.join(ROOT, *parts)) as fh:
        return fh.read()


class TestDeployWorkerWorkflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = read(".github", "workflows", "deploy-worker.yml")
        cls.readme = read("worker", "README.md")

    def test_deploy_job_runs_only_on_main(self):
        self.assertRegex(
            self.workflow,
            re.compile(
                r"^  deploy:\n(?:.*\n)*?    if: github\.ref == 'refs/heads/main'$",
                re.M,
            ),
        )

    def test_push_trigger_stays_main_only(self):
        self.assertIn("branches: [main]", self.workflow)
        self.assertIn("workflow_dispatch:", self.workflow)

    def test_readme_says_dispatch_is_main_only(self):
        self.assertIn("manual dispatch from `main`", self.readme)


if __name__ == "__main__":
    unittest.main()
