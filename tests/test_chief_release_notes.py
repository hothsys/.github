#!/usr/bin/env python3
"""Tests chief-release-notes.py (#570). Mocked bodies only, no network."""

import importlib.util
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import textwrap

SCRIPT = pathlib.Path(__file__).resolve().parent.parent / ".github/scripts/chief-release-notes.py"
spec = importlib.util.spec_from_file_location("chief_release_notes", SCRIPT)
notes = importlib.util.module_from_spec(spec)
spec.loader.exec_module(notes)

fail = 0


def check(name, got, want):
    global fail
    if got == want:
        print(f"ok   {name}")
    else:
        print(f"FAIL {name}: got {got!r} want {want!r}")
        fail = 1


NOTICE = "Unsigned build: right-click and choose Open."
HANDWRITTEN = "Handwritten notes.\n\nThanks to contributors."
GENERATED = "## What's Changed\n\n* fix: a thing in #1\n\n**Full Changelog**: v1...v2"

# Empty existing body gets just the marked notice.
merged = notes.merge("", NOTICE)
check("empty body gets marked notice", merged.count(NOTICE), 1)
check("empty body has markers", (notes.START in merged, notes.END in merged), (True, True))

# Handwritten and generated notes survive, notice prepended once.
for label, body in [("handwritten", HANDWRITTEN), ("generated", GENERATED)]:
    merged = notes.merge(body, NOTICE)
    check(f"{label} notes preserved", body in merged, True)
    check(f"{label} notice once", merged.count(NOTICE), 1)
    # Consecutive rerun: same notice, no duplication, body unchanged.
    rerun = notes.merge(merged, NOTICE)
    check(f"{label} rerun idempotent", rerun, merged)
    check(f"{label} rerun notice once", rerun.count(NOTICE), 1)

# Changed notice replaces in place, old text gone, notes preserved.
merged = notes.merge(HANDWRITTEN, NOTICE)
updated = notes.merge(merged, "> Rebuilt on the tag.")
check("changed notice present", "> Rebuilt on the tag." in updated, True)
check("old notice gone", NOTICE in updated, False)
check("notes survive notice change", HANDWRITTEN in updated, True)
check("one marked block after change", updated.count(notes.START), 1)

# Empty notice removes the marked block, keeps the notes.
cleared = notes.merge(merged, "")
check("empty notice removes block", notes.START in cleared, False)
check("empty notice keeps notes", cleared.strip(), HANDWRITTEN)
check("empty notice on empty body", notes.merge("", ""), "")

# Legacy unmarked notice at the top folds into the marked block once.
legacy = f"{NOTICE}\n\n{GENERATED}"
merged = notes.merge(legacy, NOTICE)
check("legacy notice not duplicated", merged.count(NOTICE), 1)
check("legacy generated notes preserved", GENERATED in merged, True)
check("legacy rerun idempotent", notes.merge(merged, NOTICE), merged)

# Duplicate marked blocks collapse to one.
dup = (
    f"{notes.START}\n{NOTICE}\n{notes.END}\n\n{HANDWRITTEN}\n\n{notes.START}\n{NOTICE}\n{notes.END}"
)
merged = notes.merge(dup, NOTICE)
check("duplicate blocks collapse", merged.count(notes.START), 1)
check("duplicate collapse keeps notes", HANDWRITTEN in merged, True)

# Ambiguous handwritten opening that starts with the notice words is
# not a legacy notice: exact output keeps it whole.
ambiguous = NOTICE + " Then verify the checksum.\n\nNotes."
block = f"{notes.START}\n{NOTICE}\n{notes.END}"
check(
    "ambiguous prefix preserved exactly",
    notes.merge(ambiguous, NOTICE),
    f"{block}\n\n{ambiguous}",
)

# Marked replacement preserves blank lines inside a fenced example
# and at both ends of the body: exact output, only the block changes.
old_block = f"{notes.START}\nOld notice.\n{notes.END}"
fenced = f"\n\n{old_block}\n\n```\nline\n\n\n\nline2\n```\n\n"
check(
    "fenced blank lines preserved exactly",
    notes.merge(fenced, NOTICE),
    f"\n\n{block}\n\n```\nline\n\n\n\nline2\n```\n\n",
)


# Workflow read-to-helper handoff: the API JSON goes to the helper as a
# file, so trailing newlines survive exactly for marked and unmarked
# bodies (shell command substitution would strip them).
def run_handoff(body, payload=None):
    with tempfile.TemporaryDirectory() as tmp:
        notice_file = pathlib.Path(tmp) / "notice.txt"
        notice_file.write_text(NOTICE + "\n", encoding="utf-8")
        release_file = pathlib.Path(tmp) / "release.json"
        release_file.write_text(
            json.dumps({"body": body} if payload is None else payload),
            encoding="utf-8",
        )
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--notice",
                str(notice_file),
                "--release-json",
                str(release_file),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        return result


marked_tail = f"{block}\n\n{HANDWRITTEN}\n\n\n"
result = run_handoff(marked_tail)
check("handoff marked trailing newlines exact", result.stdout, marked_tail)
check("handoff marked exit ok", result.returncode, 0)
unmarked_tail = HANDWRITTEN + "\n\n\n"
result = run_handoff(unmarked_tail)
check(
    "handoff unmarked trailing newlines exact",
    result.stdout,
    f"{block}\n\n{unmarked_tail}",
)
result = run_handoff(None)
check("handoff null body gets marked notice", result.stdout, block + "\n")
result = run_handoff("")
check("handoff empty body gets marked notice", result.stdout, block + "\n")
# A missing body key is not an empty body: the read did not prove what
# the notes are, so the helper fails before any release edit.
result = run_handoff(None, payload={"tag_name": "v1"})
check("handoff missing body key fails", result.returncode != 0, True)
check("handoff missing body key prints nothing", result.stdout, "")
# A malformed body fails the helper, so under set -e the workflow exits
# before any release edit.
result = run_handoff(42)
check("handoff non-string body fails", result.returncode != 0, True)
check("handoff non-string body prints nothing", result.stdout, "")


def run_release_notice(guide, app_kind="electron", rebuilt="false"):
    """Run only the workflow's notice assembly, never the release commands."""
    workflow = SCRIPT.parents[1] / "workflows/reusable-release.yml"
    source = workflow.read_text(encoding="utf-8")
    step = source.split("      - name: Create or update the release\n", 1)[1]
    assert re.search(
        r"^      install-guide-url:\n(?:^        .*\n)*^        default: ''$", source, re.M
    )
    assert "INSTALL_GUIDE_URL: ${{ inputs.install-guide-url }}" in step
    assembly = step.split("        run: |\n", 1)[1].split("          # Preserve existing notes", 1)[
        0
    ]
    with tempfile.TemporaryDirectory() as tmp:
        env = {
            **os.environ,
            "TMPDIR": tmp,
            "APP_KIND": app_kind,
            "REBUILT": rebuilt,
            "INSTALL_GUIDE_URL": guide,
        }
        return subprocess.run(
            ["bash", "-c", textwrap.dedent(assembly) + '\ncat "$notes"\n'],
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )


guide = "https://example.com/installing#first-launch"
with_guide = run_release_notice(guide)
check("guide fixture succeeds", with_guide.returncode, 0)
check(
    "guide fixture links only the maintained guide",
    with_guide.stdout,
    f"Installation: [see the app install guide](<{guide}>)\n\n",
)
no_guide = run_release_notice("")
check("no-guide fixture succeeds", no_guide.returncode, 0)
check("no guide omits first-launch instructions", no_guide.stdout, "")
check("zip caller unchanged", run_release_notice(guide, app_kind="zip").stdout, "")
check(
    "rebuild warning survives without an install guide",
    "not reused from a tested build" in run_release_notice("", rebuilt="true").stdout,
    True,
)
check("non-HTTPS guide is rejected", run_release_notice("http://example.com").returncode, 1)
check("guide cannot inject another line", run_release_notice(guide + "\nextra").returncode, 1)

old_notice = f"{notes.START}\n{NOTICE}\n{notes.END}"
handwritten = "Opening paragraph.\n\n"
ending = "\n\nHand-written footer.\n\n"
existing = handwritten + old_notice + ending
expected_block = f"{notes.START}\n{with_guide.stdout.strip()}\n{notes.END}"
updated = notes.merge(existing, with_guide.stdout)
check(
    "guide replaces marked old instructions, keeping handwritten bytes",
    updated,
    handwritten + expected_block + ending,
)
check("rerun with guide preserves notes", notes.merge(updated, with_guide.stdout), updated)
check(
    "rerun without guide removes only the marked block",
    notes.merge(updated, no_guide.stdout),
    handwritten + ending,
)

sys.exit(fail)
