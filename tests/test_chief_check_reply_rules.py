"""Tests for the reply-shape rules in chief.py check (hothsys/.github#417). No network.

A model reply that is only an Action Items block answered nothing, and Action
Items that name the Admiral itself echo a task back instead of answering it
(seen live on docucloak#53). Both are withheld by the safety check.
"""

import os
import pathlib
import subprocess
import sys

root = pathlib.Path(__file__).resolve().parent.parent
CHIEF = root / ".github/scripts/chief.py"
# Secret-looking env values would make every fixture trip the secret-value rule.
ENV = {
    k: v
    for k, v in os.environ.items()
    if not any(
        w in k.upper() for w in ("TOKEN", "KEY", "SECRET", "PASSWORD", "PRIVATE", "CREDENTIAL")
    )
}
fails = 0


def run(reply):
    r = subprocess.run(
        [sys.executable, str(CHIEF), "check"], input=reply.encode(), capture_output=True, env=ENV
    )
    return r.returncode, r.stdout.decode().strip()


def check(name, reply, want_code, want_reason=None):
    global fails
    code, out = run(reply)
    ok = code == want_code and (want_reason is None or want_reason in out)
    if ok:
        print("ok  ", name)
    else:
        fails += 1
        print("FAIL", name, "got", (code, out), "want", want_code, want_reason)


check(
    "plain answer with None items passes",
    "Priority belongs to triage; this job cannot set it.\n\n## Action Items\nNone",
    0,
)
check(
    "self-addressed action item is withheld",
    "Acknowledged.\n\n## Action Items\n- @admiral-worlock[bot]: set priority on this issue.",
    1,
    "self-action-item",
)
check(
    "reply that is only an Action Items block is withheld",
    "## Action Items\n- [ ] A human picks this up.",
    1,
    "no-answer-text",
)
check(
    "mentioning the Admiral in the answer text is fine",
    "@admiral-worlock[bot] cannot set labels from this job; triage owns priority.\n\n## Action Items\nNone",
    0,
)
check(
    "unheaded Action Items line also counts",
    "On it.\n\nAction Items\n- @admiral-worlock[bot]: do the thing.",
    1,
    "self-action-item",
)
check(
    "answer naming another owner passes",
    "Vetch's read is next.\n\n## Action Items\n- [ ] @VetchTheSpy: review the plan.",
    0,
)

sys.exit(1 if fails else 0)
