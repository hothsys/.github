"""Shape test for the plain-commands gate in reusable-chief-respond.yml
(#816): first lines starting like a plain phrase reach the tested script
(which applies exact phrases and answers near misses), and the model
respond job excludes those prefixes so only one job fires. A phrase on a
later line matches neither prefix, so the respond job answers it.
Stdlib only."""

import os
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKFLOW = os.path.join(ROOT, ".github/workflows/reusable-chief-respond.yml")

failures = []


def check(name, ok):
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        failures.append(name)


text = Path(WORKFLOW).read_text()
for phrase in ("move to ", "move this to ", "close this"):
    check(
        f"gate passes '{phrase}'",
        f"startsWith(github.event.comment.body, '@admiral-worlock {phrase}')" in text,
    )
    check(
        f"respond job excludes '{phrase}'",
        f"!startsWith(github.event.comment.body, '@admiral-worlock {phrase}')" in text,
    )
check("handler script is invoked", "chief/plain_commands.py" in text)
check("plain job needs a trusted actor", "vars.TRUSTED_ACTORS" in text)

raise SystemExit(1 if failures else 0)
