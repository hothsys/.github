#!/usr/bin/env python3
"""Tests for the chief-of-staff status description wording (hothsys/.github#422).

The reason leads, the risk follows in parentheses: "CI is still running
(risk: high)", never "high risk: CI is still running".
"""

import importlib.util
import pathlib
import sys

root = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("chief_gate", root / ".github/scripts/chief/gate.py")
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)
fails = 0


def check(name, a, b):
    global fails
    if a == b:
        print("ok  ", name)
    else:
        fails += 1
        print("FAIL", name, "got", repr(a), "want", repr(b))


check(
    "pending CI wait leads with the reason",
    g.status_text({"why": "CI is still running", "risk": "high"}),
    "CI is still running (risk: high)",
)
check(
    "approved state keeps the risk suffix",
    g.status_text({"why": "peer-approved on the latest commit, CI passing", "risk": "low"}),
    "peer-approved on the latest commit, CI passing (risk: low)",
)
check(
    "failure leads with the failure",
    g.status_text({"why": "CI is failing", "risk": "medium"}),
    "CI is failing (risk: medium)",
)
check(
    "description stays within the 140 character cap",
    len(g.status_text({"why": "x" * 200, "risk": "high"})),
    140,
)

sys.exit(1 if fails else 0)
