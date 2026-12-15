"""Shape test for the handoff gate in reusable-chief-respond.yml (#596): the
workflow passes candidate comments through with a contains check, and the
precise standalone-line rule stays in the tested script. Stdlib only."""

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
check(
    "gate passes candidate handoff comments",
    "contains(github.event.comment.body, '@admiral-worlock - re-assign to me')" in text,
)
check(
    "gate no longer requires an exact entire-body match",
    "github.event.comment.body == '@admiral-worlock - re-assign to me'" not in text,
)
check("handler script is invoked for the command", "chief/handoff.py" in text)
check(
    "respond job excludes handoff candidates, so only one job fires",
    "!contains(github.event.comment.body, '@admiral-worlock - re-assign to me')" in text,
)
check(
    "respond job no longer uses the exact entire-body exclusion",
    "github.event.comment.body != '@admiral-worlock - re-assign to me'" not in text,
)

raise SystemExit(1 if failures else 0)
