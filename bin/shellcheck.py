#!/usr/bin/env python3
"""Shellcheck every shell surface in this repo.

Covers scripts/**/*.sh, .github/scripts/**/*.sh and every run: block in
.github/workflows/*.yml, and lints the workflow files themselves: valid
YAML with no duplicate keys, a trigger, and jobs that each either call a
reusable workflow or run steps on a runner. GitHub expressions (${{ ... }}) are masked before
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


class _NoDuplicates(yaml.SafeLoader):
    """SafeLoader that refuses duplicate mapping keys instead of keeping the last."""


def _mapping(loader, node):
    seen = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=True)
        if key in seen:
            raise ValueError(f"duplicate key {key!r} at line {key_node.start_mark.line + 1}")
        seen.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node)


_NoDuplicates.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def load_workflow(text: str):
    return yaml.load(text, Loader=_NoDuplicates)


def workflow_problems(doc) -> list:
    """Structural problems GitHub would reject or silently misread."""
    if not isinstance(doc, dict):
        return ["top level is not a mapping"]
    problems = []
    if not (doc.get("on") or doc.get(True)):
        problems.append("no trigger (on:)")
    jobs = doc.get("jobs")
    if not isinstance(jobs, dict) or not jobs:
        return [*problems, "no jobs"]
    for name, job in jobs.items():
        if not isinstance(job, dict):
            problems.append(f"job {name}: not a mapping")
            continue
        if "uses" in job:
            if "steps" in job or "runs-on" in job:
                problems.append(f"job {name}: reusable call also sets steps or runs-on")
            continue
        if "runs-on" not in job:
            problems.append(f"job {name}: no runs-on and no reusable uses")
        steps = job.get("steps")
        if not isinstance(steps, list) or not steps:
            problems.append(f"job {name}: no steps")
            continue
        for i, step in enumerate(steps):
            if not isinstance(step, dict) or ("run" in step) == ("uses" in step):
                problems.append(f"job {name} step {i}: needs exactly one of run or uses")
    return problems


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
            try:
                doc = load_workflow(fh.read())
            except (yaml.YAMLError, ValueError) as exc:
                print(f"--- {os.path.relpath(wf, root)}\n{exc}")
                findings += 1
                continue
        for problem in workflow_problems(doc):
            print(f"--- {os.path.relpath(wf, root)}\n{problem}")
            findings += 1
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
