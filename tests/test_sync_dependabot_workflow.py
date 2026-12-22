"""Trigger and separation guards for sync-dependabot.yml (#568, #703, #709).

Stdlib only, like the rest of tests/: the chief script test job installs no
PyYAML, so these read the workflow as text. They pin the acceptance criteria:
the renderer is a push trigger, a weekly schedule exists, the schedule runs
only the read-only drift check, the drift check cannot write, the sync job
only runs from main, each sync branch is rebuilt fresh from main, and a
repo that needs no sync PR has any stale sync branch and PR removed.
"""

import os
import re
import unittest

WORKFLOW = os.path.join(
    os.path.dirname(__file__), "..", ".github", "workflows", "sync-dependabot.yml"
)


def read_workflow():
    with open(WORKFLOW) as fh:
        return fh.read()


def job_section(text, job):
    """The text of one job, from its `  <job>:` line to the next job."""
    match = re.search(rf"^  {re.escape(job)}:\n(.*?)(?=^  \S|\Z)", text, re.M | re.S)
    if match is None:
        raise AssertionError(f"job {job!r} not found in sync-dependabot.yml")
    return match.group(1)


class TestSyncDependabotWorkflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = read_workflow()
        cls.sync = job_section(cls.text, "sync")
        cls.drift = job_section(cls.text, "drift-check")

    def test_renderer_and_template_are_push_paths(self):
        paths = re.search(r"^\s+paths: \[(.*)\]$", self.text, re.M)
        self.assertIsNotNone(paths)
        self.assertIn("configs/dependabot.template.yml", paths.group(1))
        self.assertIn("scripts/render-dependabot.py", paths.group(1))

    def test_weekly_schedule_exists(self):
        cron = re.search(r'cron: "(\S+) (\S+) (\S+) (\S+) (\S+)"', self.text)
        self.assertIsNotNone(cron)
        # Weekly: a fixed day of week, any day of month.
        self.assertEqual(cron.group(4), "*")
        self.assertIn(cron.group(5), list("0123456"))

    def test_schedule_runs_only_the_drift_check(self):
        self.assertIn("github.event_name != 'schedule'", self.sync)
        self.assertIn("github.event_name == 'schedule'", self.drift)

    def test_sync_only_runs_from_main(self):
        # A manual dispatch from any other ref skips the sync job, so it
        # never runs that branch's copy of the renderer (#703).
        self.assertIn("github.ref == 'refs/heads/main'", self.sync)

    def test_sync_branch_is_rebuilt_fresh_from_main(self):
        # The branch starts from the target repo's main every run, never
        # from the existing remote sync branch (#709).
        self.assertIn("fetch -q --depth 1 origin main", self.sync)
        self.assertIn('git checkout -q -B "chore/dependabot-sync" FETCH_HEAD', self.sync)
        self.assertNotIn("fetch -q --depth 1 origin chore/dependabot-sync", self.sync)
        self.assertNotIn('git checkout -q -b "chore/dependabot-sync"', self.sync)

    def test_sync_push_leases_against_the_recorded_remote_tip(self):
        # Replacing the old sync branch is a leased force push: it fails
        # rather than clobbering a branch updated since the tip was read.
        # The same lease covers the absent-branch case (empty expected
        # value), so there is no unleased plain push.
        self.assertIn(
            "ls-remote origin refs/heads/chore/dependabot-sync", self.sync
        )
        self.assertIn(
            '--force-with-lease="refs/heads/chore/dependabot-sync:${remote_sync}"',
            self.sync,
        )
        self.assertNotIn('git push -q origin "chore/dependabot-sync"', self.sync)
        # A missing main is decided by an exact ref check, so a fetch
        # failure is a real error, not a skip.
        self.assertIn("ls-remote origin refs/heads/main", self.sync)
        self.assertNotIn('if ! git -C "$work" fetch', self.sync)

    def test_no_drift_removes_stale_sync_branch_and_pr(self):
        # When the config already matches main (or no ecosystem applies),
        # an existing sync PR must not stay open with stale contents: the
        # branch is deleted under the same lease, then the PR is closed
        # or explained. The PR lookup is scoped to this org's branch, so
        # a fork branch with the same name is never touched.
        self.assertIn(
            'origin ":refs/heads/chore/dependabot-sync"', self.sync
        )
        self.assertIn('head="hothsys:chore/dependabot-sync"', self.sync)
        self.assertIn("gh pr close", self.sync)
        self.assertLess(
            self.sync.index('origin ":refs/heads/chore/dependabot-sync"'),
            self.sync.index("gh pr close"),
        )
        self.assertNotIn("gh pr close", self.drift)

    def test_render_failure_is_not_no_applicable_ecosystems(self):
        # A renderer crash fails the sync; it is never read as an empty
        # render, which would skip the repo and could remove a sync PR.
        self.assertIn(
            'if ! python3 "$GITHUB_WORKSPACE/scripts/render-dependabot.py"',
            self.sync,
        )
        self.assertIn("Rendering dependabot config failed", self.sync)

    def test_existing_sync_pr_checked_before_create(self):
        # An already-open sync PR is found by lookup, so a real
        # `gh pr create` failure is never masked as "already exists".
        self.assertNotIn('|| echo "PR already exists', self.sync)
        self.assertLess(
            self.sync.index("existing_pr=$(gh api"),
            self.sync.index("gh pr create"),
        )

    def test_both_jobs_keep_the_enable_gate_and_repo_exclusion(self):
        for section in (self.sync, self.drift):
            self.assertIn("vars.DEPENDABOT_SYNC_ENABLED == 'true'", section)
            self.assertIn('[ "$repo" = ".github" ] && continue', section)

    def test_drift_check_is_read_only(self):
        for write in ("git push", "git commit", "gh pr create", "git checkout -b"):
            self.assertNotIn(write, self.drift)

    def test_drift_check_uses_read_only_app_token_not_pat(self):
        self.assertNotIn("DEPENDABOT_SYNC_PAT", self.drift)
        self.assertIn("actions/create-github-app-token@v3", self.drift)
        self.assertIn("permission-contents: read", self.drift)
        self.assertNotIn("permission-contents: write", self.drift)
        self.assertIn("steps.app.outputs.token", self.drift)
        # The write path keeps the PAT; only the scheduled drift job drops it.
        self.assertIn("secrets.DEPENDABOT_SYNC_PAT", self.sync)

    def test_drift_check_reports_and_fails_on_drift(self):
        self.assertIn("GITHUB_STEP_SUMMARY", self.drift)
        self.assertIn("::warning title=Dependabot drift::", self.drift)
        self.assertIn("exit 1", self.drift)


if __name__ == "__main__":
    unittest.main()
