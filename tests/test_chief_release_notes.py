#!/usr/bin/env python3
"""Tests chief-release-notes.py (#570). Mocked bodies only, no network."""

import importlib.util
import pathlib
import sys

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
dup = f"{notes.START}\n{NOTICE}\n{notes.END}\n\n{HANDWRITTEN}\n\n{notes.START}\n{NOTICE}\n{notes.END}"
merged = notes.merge(dup, NOTICE)
check("duplicate blocks collapse", merged.count(notes.START), 1)
check("duplicate collapse keeps notes", HANDWRITTEN in merged, True)

sys.exit(fail)
