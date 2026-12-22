"""Exercise the actual inline scan step without network access or GitHub writes."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/reusable-security-audit.yml"


def scan_script():
    text = WORKFLOW.read_text()
    block = text.split("      - name: Scan for known vulnerabilities\n", 1)[1]
    block = block.split("        run: |\n", 1)[1].split("\n      - name:", 1)[0]
    return "\n".join(line[10:] for line in block.splitlines())


class ScanOutcomes(unittest.TestCase):
    def run_scan(self, code):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scanner = root / "osv-scanner"
            scanner.write_text(f"#!/bin/bash\nexit {code}\n")
            scanner.chmod(0o755)
            output = root / "output"
            summary = root / "summary"
            script = scan_script().replace("/tmp/", f"{root}/")
            result = subprocess.run(
                ["bash", "-e", "-o", "pipefail", "-c", script],
                env={
                    **os.environ,
                    "GITHUB_OUTPUT": str(output),
                    "GITHUB_STEP_SUMMARY": str(summary),
                },
                capture_output=True,
                text=True,
                check=False,
            )
            return (
                result,
                output.read_text() if output.exists() else "",
                summary.read_text() if summary.exists() else "",
            )

    def test_clean(self):
        result, output, summary = self.run_scan(0)
        self.assertEqual(result.returncode, 0)
        self.assertIn("status=clean\n", output)
        self.assertIn("found=false\n", output)
        self.assertIn("Result: clean", summary)

    def test_findings(self):
        result, output, _ = self.run_scan(1)
        self.assertEqual(result.returncode, 0)
        self.assertIn("status=findings\n", output)
        self.assertIn("found=true\n", output)

    def test_no_packages_is_not_clean(self):
        result, output, summary = self.run_scan(128)
        self.assertEqual(result.returncode, 0)
        self.assertIn("status=not-applicable\n", output)
        self.assertIn("found=unknown\n", output)
        self.assertNotIn("found=false", output)
        self.assertIn("not a clean security scan", summary)
        self.assertIn("left open", summary)

    def test_other_errors_fail_closed(self):
        for code in (2, 126, 127, 129, 130):
            with self.subTest(code=code):
                result, output, _ = self.run_scan(code)
                self.assertEqual(result.returncode, code)
                self.assertEqual(output, "")

    def test_issue_steps_require_the_exact_status(self):
        text = WORKFLOW.read_text()
        report = text.split("      - name: Report findings as an issue\n", 1)[1]
        close = text.split("      - name: Close audit issue when clean\n", 1)[1]
        self.assertIn("if: steps.scan.outputs.status == 'findings'", report.split("env:", 1)[0])
        self.assertIn("if: steps.scan.outputs.status == 'clean'", close.split("env:", 1)[0])


def report_script():
    text = WORKFLOW.read_text()
    block = text.split("      - name: Report findings as an issue\n", 1)[1]
    block = block.split("        run: |\n", 1)[1].split("\n      - name:", 1)[0]
    return "\n".join(line[10:] for line in block.splitlines())


class ReportStep(unittest.TestCase):
    """Run the real report step with a fake gh that logs its arguments."""

    def run_report(self, existing=None, create_fails=False, assignee=None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "osv-report.md").write_text("| OSV URL | Package |\n| x | glob |\n")
            listing = "[]" if existing is None else json.dumps([existing])
            (root / "list.json").write_text(listing)
            gh = root / "gh"
            gh.write_text(
                "#!/bin/bash\n"
                'echo "$*" >> "$LOG"\n'
                'if [ "$1 $2" = "issue list" ]; then cat "$LISTFILE"; fi\n'
                'if [ "$1 $2" = "issue create" ] && [ -n "$CREATE_FAILS" ] && [[ "$*" == *--assignee* ]]; then exit 1; fi\n'
                "exit 0\n"
            )
            gh.chmod(0o755)
            env = {
                **os.environ,
                "PATH": f"{root}:{os.environ['PATH']}",
                "LOG": str(root / "log"),
                "LISTFILE": str(root / "list.json"),
                "GITHUB_SERVER_URL": "https://github.com",
                "GITHUB_REPOSITORY": "o/r",
                "GITHUB_RUN_ID": "1",
                "AUDIT_ASSIGNEE": assignee or "mindfazer",
            }
            if create_fails:
                env["CREATE_FAILS"] = "1"
            script = report_script().replace("/tmp/", f"{root}/")
            result = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", script], env=env, capture_output=True, text=True, check=False)
            log = (root / "log").read_text().splitlines() if (root / "log").exists() else []
            body = (root / "issue-body.md").read_text() if (root / "issue-body.md").exists() else ""
            return result, log, body

    TITLE = "Security audit: known vulnerabilities in dependencies"

    def test_new_issue_is_created_with_an_assignee(self):
        result, log, _ = self.run_report()
        self.assertEqual(result.returncode, 1)
        creates = [line for line in log if line.startswith("issue create")]
        self.assertEqual(len(creates), 1)
        self.assertIn("--assignee mindfazer", creates[0])

    def test_assignee_can_be_overridden(self):
        _, log, _ = self.run_report(assignee="VetchTheSpy")
        self.assertIn("--assignee VetchTheSpy", [line for line in log if line.startswith("issue create")][0])

    def test_create_falls_back_to_no_assignee(self):
        result, log, _ = self.run_report(create_fails=True)
        creates = [line for line in log if line.startswith("issue create")]
        self.assertEqual(len(creates), 2)
        self.assertNotIn("--assignee", creates[1])
        self.assertEqual(result.returncode, 1)
        self.assertIn("could not assign", result.stdout)

    def test_existing_unassigned_issue_gets_the_assignee(self):
        result, log, _ = self.run_report(existing={"number": 73, "title": self.TITLE, "assignees": []})
        self.assertEqual(result.returncode, 1)
        self.assertTrue(any(line.startswith("issue edit 73 --body-file") for line in log))
        self.assertIn("issue edit 73 --add-assignee mindfazer", log)
        self.assertFalse(any(line.startswith("issue create") for line in log))

    def test_existing_assigned_issue_keeps_its_assignee(self):
        _, log, _ = self.run_report(existing={"number": 73, "title": self.TITLE, "assignees": [{"login": "VetchTheSpy"}]})
        self.assertFalse(any("--add-assignee" in line for line in log))

    def test_other_issue_with_a_similar_title_is_not_reused(self):
        _, log, _ = self.run_report(existing={"number": 9, "title": "Security audit: something else", "assignees": []})
        self.assertTrue(any(line.startswith("issue create") for line in log))
        self.assertFalse(any(line.startswith("issue edit 9") for line in log))

    def test_body_has_a_real_next_step(self):
        _, _, body = self.run_report()
        self.assertIn("<!-- osv-scanner-audit -->", body)
        self.assertIn("Next step: bump each package", body)
        self.assertNotIn("matching Dependabot PR when one exists", body)


    def test_daily_scanner_download_is_verified_like_the_pr_one(self):
        daily = WORKFLOW.read_text()
        pr = WORKFLOW.with_name("reusable-pr-security-audit.yml").read_text()
        hashes = lambda text: set(__import__("re").findall(r"\b[0-9a-f]{64}\b", text))
        self.assertTrue(hashes(daily))
        self.assertEqual(hashes(daily), hashes(pr))
        self.assertIn("sha256sum -c -", daily)


class AdvisoryScan(unittest.TestCase):
    def run_advisory(self, code, ready="success"):
        workflow = WORKFLOW.with_name("reusable-pr-security-audit.yml").read_text()
        block = workflow.split("      - name: Report advisory result\n", 1)[1]
        script = "\n".join(line[10:] for line in block.split("        run: |\n", 1)[1].splitlines())
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scanner = root / "osv-scanner"
            scanner.write_text(
                "#!/bin/bash\n"
                "[[ $* == *--no-call-analysis=go* && $* == *--no-resolve* ]] || exit 125\n"
                'printf "Synthetic advisory table\\n" > "$RUNNER_TEMP/pr-osv-report.md"\n'
                f"exit {code}\n"
            )
            scanner.chmod(0o755)
            summary = root / "summary"
            result = subprocess.run(
                ["bash", "-c", script],
                env={**os.environ, "RUNNER_TEMP": directory, "GITHUB_STEP_SUMMARY": str(summary), "SCANNER_READY": ready},
                cwd=root,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout, summary.read_text()

    def test_only_public_pull_requests_and_no_write_permissions(self):
        text = WORKFLOW.with_name("reusable-pr-security-audit.yml").read_text()
        self.assertIn("github.event_name == 'pull_request'", text)
        self.assertIn("github.event.repository.private == false", text)
        self.assertIn("persist-credentials: false", text)
        for term in ("issues: write", "pull-requests: write", "pull_request_target", "GH_TOKEN", "secrets."):
            self.assertNotIn(term, text)

    def test_advisory_findings_warn_and_show_report(self):
        log, summary = self.run_advisory(1)
        self.assertIn("::warning::", log)
        self.assertIn("Result: findings", summary)
        self.assertIn("Synthetic advisory table", summary)

    def test_clean_and_unsupported_are_distinct(self):
        self.assertIn("no known advisories reported", self.run_advisory(0)[1])
        self.assertIn("not applicable", self.run_advisory(128)[1])
        self.assertNotIn("no known advisories reported", self.run_advisory(128)[1])

    def test_install_and_scan_errors_are_not_clean(self):
        for status, summary in ((2, "scanner error"), (127, "scanner error")):
            log, text = self.run_advisory(status)
            self.assertIn("::warning::", log)
            self.assertIn(summary, text)
            self.assertIn("No clean result", text)
        self.assertIn("scanner unavailable", self.run_advisory(0, ready="failure")[1])


if __name__ == "__main__":
    unittest.main()
