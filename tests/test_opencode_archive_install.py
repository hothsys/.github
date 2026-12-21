"""The workflow installer verifies both downloads and restored archives before use."""

import hashlib
import os
import re
import subprocess
import tarfile
import tempfile
import textwrap
import unittest
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
MODES = ("respond", "sweep", "triage")


class OpencodeArchiveInstallTest(unittest.TestCase):
    def read_installer(self, name):
        workflow = (WORKFLOWS / f"reusable-chief-{name}.yml").read_text()
        cache = "${{ runner.temp }}/chief-opencode/opencode.tar.gz"
        self.assertEqual(workflow.count(f"path: {cache}"), 2)
        self.assertNotIn("~/.opencode/bin", workflow)
        marker = "      - name: Install opencode from the verified archive\n"
        restore = workflow.index("        id: opencode-archive\n")
        install = workflow.index(marker)
        save = workflow.index("      - uses: actions/cache/save@v6\n", install)
        run = workflow.index("      - name: Run opencode\n", save)
        self.assertLess(restore, install)
        self.assertLess(save, run)
        step = workflow[install:save]
        self.assertIn("        shell: bash\n", step)
        return textwrap.dedent(step.split("        run: |\n", 1)[1])

    def run_install(self, name, cached):
        script = self.read_installer(name)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "upstream.tar.gz"
            exe = root / "fixture-opencode"
            exe.write_text("#!/bin/sh\nprintf 'verified fixture\\n'\n")
            exe.chmod(0o755)
            with tarfile.open(source, "w:gz") as tar:
                tar.add(exe, arcname="opencode")
            archive = root / "chief-opencode" / "opencode.tar.gz"
            bin_dir = root / "commands"
            bin_dir.mkdir()
            curl = bin_dir / "curl"
            curl.write_text('#!/bin/sh\nprintf "called\\n" > "$CURL_LOG"\ncp "$FIXTURE_ARCHIVE" "$3"\n')
            curl.chmod(0o755)
            if cached is not None:
                archive.parent.mkdir()
                archive.write_bytes(source.read_bytes() if cached else b"invalid archive")
            path_file = root / "github-path"
            curl_log = root / "curl-log"
            env = dict(
                os.environ,
                PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                RUNNER_TEMP=str(root),
                GITHUB_PATH=str(path_file),
                CURL_LOG=str(curl_log),
                FIXTURE_ARCHIVE=str(source),
            )
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            script, count = re.subn(r"sha=[a-f0-9]{64}", f"sha={digest}", script)
            self.assertEqual(count, 2)
            result = subprocess.run(
                ["bash", "-eo", "pipefail", "-c", script], env=env, capture_output=True, text=True
            )
            if cached is False:
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("FAILED", result.stdout + result.stderr)
                self.assertFalse(path_file.exists())
                self.assertFalse(list(root.glob("chief-opencode-bin.*")))
                self.assertFalse(curl_log.exists())
                return
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(curl_log.exists(), cached is None)
            installed = Path(path_file.read_text().strip()) / "opencode"
            self.assertEqual(subprocess.check_output([installed], text=True), "verified fixture\n")

    def test_fresh_download(self):
        for name in MODES:
            with self.subTest(name=name):
                self.run_install(name, None)

    def test_valid_cache_restore(self):
        for name in MODES:
            with self.subTest(name=name):
                self.run_install(name, True)

    def test_invalid_restore_stops_before_installing(self):
        for name in MODES:
            with self.subTest(name=name):
                self.run_install(name, False)


if __name__ == "__main__":
    unittest.main()
