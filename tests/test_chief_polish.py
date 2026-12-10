#!/usr/bin/env python3
"""Tests for chief.py polish: self-mention strip and per-person None collapse
(issue #420, seen live on .github#419 comment 7572390846)."""

import pathlib
import subprocess
import sys

root = pathlib.Path(__file__).resolve().parent.parent
CHIEF = root / ".github" / "scripts" / "chief.py"
fails = 0


def polish(reply):
    r = subprocess.run(
        [sys.executable, str(CHIEF), "polish"],
        check=False,
        input=reply.encode(),
        capture_output=True,
    )
    return r.returncode, r.stdout.decode()


def check(name, reply, want):
    global fails
    code, out = polish(reply)
    ok = code == 0 and out == want
    if ok:
        print("ok  ", name)
    else:
        fails += 1
        print("FAIL", name, "\n  code:", code, "\n  want:", repr(want), "\n  got: ", repr(out))


check(
    "leading self-mention stripped, opener capitalized",
    "@admiral-worlock - understood. The API token is set up.\n\n## Action Items\nNone\n",
    "Understood. The API token is set up.\n\n## Action Items\nNone\n",
)
check(
    "bot-suffixed mention with colon stripped",
    "@admiral-worlock[bot]: noted.\n",
    "Noted.\n",
)
check(
    "mention-only line is dropped",
    "@admiral-worlock\nOn it now.\n",
    "On it now.\n",
)
check(
    "self-mention inside the answer stays",
    "The respond job (admiral-worlock) cannot set labels.\n",
    "The respond job (admiral-worlock) cannot set labels.\n",
)
check(
    "per-person Nones collapse to a single None",
    "Understood.\n\n## Action Items\n- Boss (@hgosalia): None - setup complete\n- @mindfazer: None\n- @VetchTheSpy: None\n",
    "Understood.\n\n## Action Items\nNone\n",
)
check(
    "mixed block drops only the None entries",
    "Done.\n\n## Action Items\n- @mindfazer: None\n- [ ] @VetchTheSpy: review the plan.\n",
    "Done.\n\n## Action Items\n- [ ] @VetchTheSpy: review the plan.\n",
)
check(
    "all-real block is untouched",
    "On it.\n\n## Action Items\n- [ ] @VetchTheSpy: review the plan.\n",
    "On it.\n\n## Action Items\n- [ ] @VetchTheSpy: review the plan.\n",
)
check(
    "task that merely mentions 'none' is not collapsed",
    "Fixed.\n\n## Action Items\n- [ ] @mindfazer: do none of the old steps.\n",
    "Fixed.\n\n## Action Items\n- [ ] @mindfazer: do none of the old steps.\n",
)

sys.exit(1 if fails else 0)
