import importlib.util
import os
import stat
import tempfile
import unittest
from unittest import mock

spec = importlib.util.spec_from_file_location(
    "shellcheck_lint", os.path.join(os.path.dirname(__file__), "..", "bin", "shellcheck.py")
)
sc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sc)


class FakeCompleted:
    def __init__(self, returncode, stdout=""):
        self.returncode = returncode
        self.stdout = stdout


class TestMask(unittest.TestCase):
    def test_masks_github_expressions(self):
        self.assertEqual(
            sc.mask('echo "${{ github.sha }}" and ${{a.b}}'), 'echo "GH_EXPR" and GH_EXPR'
        )

    def test_leaves_plain_shell_alone(self):
        self.assertEqual(sc.mask('echo "$HOME"'), 'echo "$HOME"')


class TestRunShellcheck(unittest.TestCase):
    def test_clean_surface_returns_zero(self):
        with mock.patch("subprocess.run", return_value=FakeCompleted(0)) as run:
            self.assertEqual(sc.run_shellcheck("x.sh", "label"), 0)
        run.assert_called_once_with(
            ["shellcheck", "-S", "warning", "x.sh"], capture_output=True, text=True
        )

    def test_findings_return_one_and_print_label(self):
        with mock.patch("subprocess.run", return_value=FakeCompleted(1, "x.sh:1:1: warning: bad")):
            with mock.patch("builtins.print") as pr:
                self.assertEqual(sc.run_shellcheck("x.sh", "wf.yml :: job step 0"), 1)
        printed = "\n".join(str(c.args[0]) for c in pr.call_args_list)
        self.assertIn("wf.yml :: job step 0", printed)
        self.assertIn("warning: bad", printed)


class TestMain(unittest.TestCase):
    def test_counts_scripts_and_run_blocks(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, ".github", "workflows"))
            os.makedirs(os.path.join(root, "scripts"))
            with open(os.path.join(root, "scripts", "a.sh"), "w") as f:
                f.write("#!/usr/bin/env bash\necho hi\n")
            with open(os.path.join(root, ".github", "workflows", "w.yml"), "w") as f:
                f.write(
                    "on: push\njobs:\n  build:\n    runs-on: ubuntu-latest\n    steps:\n"
                    "      - run: echo one\n      - uses: actions/checkout@v7\n      - run: echo two\n"
                )
            calls = []

            def fake_run(cmd, capture_output, text):
                calls.append(cmd[2])
                return FakeCompleted(0)

            with mock.patch.dict(os.environ, {"GITHUB_WORKSPACE": root}):
                with mock.patch("subprocess.run", side_effect=fake_run):
                    self.assertEqual(sc.main(), 0)
            # One script file plus two run blocks.
            self.assertEqual(len(calls), 3)

    def test_returns_one_when_any_surface_is_dirty(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, ".github", "workflows"))
            with open(os.path.join(root, ".github", "workflows", "w.yml"), "w") as f:
                f.write("on: push\njobs:\n  build:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo one\n")
            with mock.patch.dict(os.environ, {"GITHUB_WORKSPACE": root}):
                with mock.patch("subprocess.run", return_value=FakeCompleted(1, "bad")):
                    with mock.patch("builtins.print"):
                        self.assertEqual(sc.main(), 1)


class TestWorkflowLint(unittest.TestCase):
    def test_duplicate_keys_are_refused(self):
        with self.assertRaises(ValueError):
            sc.load_workflow("on: push\non: pull_request\njobs: {}\n")

    def test_structural_problems(self):
        self.assertIn("no trigger (on:)", sc.workflow_problems({"jobs": {"a": {"uses": "x/y@v1"}}}))
        problems = sc.workflow_problems(
            {"on": "push", "jobs": {"a": {"steps": [{"run": "echo", "uses": "x/y@v1"}]}}}
        )
        self.assertTrue(any("no runs-on" in p for p in problems))
        self.assertTrue(any("exactly one of run or uses" in p for p in problems))
        good = {"on": "push", "jobs": {"a": {"runs-on": "ubuntu-latest", "steps": [{"run": "echo"}]}}}
        self.assertEqual(sc.workflow_problems(good), [])


if __name__ == "__main__":
    unittest.main()
