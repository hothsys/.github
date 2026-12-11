#!/usr/bin/env python3
"""Shellcheck every shell surface in this repo.

Covers scripts/**/*.sh, .github/scripts/**/*.sh and every run: block in
.github/workflows/*.yml. GitHub expressions (${{ ... }}) are masked before
shellcheck runs and each extracted block gets a bash shebang, so the findings
are about our shell, not the Actions expression syntax.

Needs the shellcheck binary and PyYAML. Exit 1 when any surface has findings.
"""

from __future__ import annotations

import glob
import os
import re
import subprocess
import sys
import tempfile

import yaml

EXPR = re.compile(r"\$\{\{.*?\}\}", re.S)
SEVERITY = "warning"


def mask(text: str) -> str:
    """Replace GitHub expressions with a plain word."""
    return EXPR.sub("GH_EXPR", text)


def run_shellcheck(path: str, label: str) -> int:
    """Return 1 when shellcheck reports findings for path."""
    r = subprocess.run(["shellcheck", "-S", SEVERITY, path], capture_output=True, text=True)
    if r.returncode == 0:
        return 0
    print(f"--- {label}")
    print(r.stdout.strip())
    return 1


def repo_root() -> str:
    return os.environ.get("GITHUB_WORKSPACE") or os.path.dirname(
        os.path.dirname(os.path.abspath(__file__))
    )


def main() -> int:
    root = repo_root()
    findings = 0
    scripts = sorted(
        glob.glob(os.path.join(root, "scripts", "**", "*.sh"), recursive=True)
        + glob.glob(os.path.join(root, ".github", "scripts", "**", "*.sh"), recursive=True)
    )
    for sc in scripts:
        findings += run_shellcheck(sc, os.path.relpath(sc, root))
    for wf in sorted(glob.glob(os.path.join(root, ".github", "workflows", "*.yml"))):
        with open(wf) as fh:
            doc = yaml.safe_load(fh)
        for job_name, job in ((doc or {}).get("jobs") or {}).items():
            for i, step in enumerate((job or {}).get("steps") or []):
                body = (step or {}).get("run")
                if not body:
                    continue
                with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as f:
                    f.write("#!/usr/bin/env bash\n" + mask(body))
                    tmp = f.name
                label = f"{os.path.relpath(wf, root)} :: {job_name} step {i}"
                findings += run_shellcheck(tmp, label)
                os.unlink(tmp)
    if findings:
        print(f"{findings} shell surface(s) need attention")
        return 1
    print("shell surfaces clean")
    return 0


if __name__ == "__main__":
    sys.exit(main())
