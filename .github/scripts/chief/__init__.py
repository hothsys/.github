"""Subcommand registry for chief.py (#427).

Each entry maps a subcommand name to "module:function", imported lazily by
chief.py at dispatch so one broken module never takes down the others. One
entry per migrated script; the name matches the old script name with the
"chief-" prefix dropped.
"""

REGISTRY = {
    "board": "chief.board:run",
    "board-item": "chief.board_item:run",
    "check": "chief.check:run",
    "close-trackers": "chief.close_trackers:run",
    "conflicts": "chief.conflicts:run",
    "digest": "chief.digest:run",
    "digest-all": "chief.digest_all:run",
    "dismiss": "chief.dismiss:run",
    "gate": "chief.gate:run",
    "gatewatch": "chief.gatewatch:run",
    "measure": "chief.measure:run",
    "nudge": "chief.nudge:run",
    "polish": "chief.polish:run",
    "policy": "chief.policy:run",
    "priority": "chief.priority:run",
    "react": "chief.react:run",
    "triage-recovery": "chief.triage_recovery:run",
    "unblock": "chief.unblock:run",
}
