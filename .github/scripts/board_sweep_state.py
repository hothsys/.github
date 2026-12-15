"""Pure planner. Only a complete scan can produce a commit candidate.

The hosted adapter must restore from the last successful run, publish the
summary, upload the candidate, then succeed. A failed run's artifact is ignored.
Stable IDs must represent a pending ask, not the issue's update timestamp.
"""

from dataclasses import dataclass

VERSION = 1
MAX_ITEMS = 150
NEW_LIMIT = 12
OVERDUE_LIMIT = 3
HOURS_48 = 48 * 3600
REMINDER_INTERVAL = 24 * 3600


@dataclass(frozen=True)
class Ask:
    key: str
    since: int
    blocking: bool = False


def plan(previous, active, uncertain, *, complete, now, allow_bootstrap=False):
    """Return new IDs, overdue IDs and an immutable-by-convention checkpoint.

    `uncertain` contains identities whose status or presence cannot be resolved
    by a complete read. Carry them forward without suppressing later delivery.
    Any incomplete source must set complete=False; it never advances state.
    """
    if not complete:
        return [], [], None
    if type(now) is not int or now < 0 or len(active) + len(uncertain) > MAX_ITEMS:
        raise ValueError("State bounds violated")
    active = {a.key: a for a in active}
    uncertain = set(uncertain)
    if active.keys() & uncertain:
        raise ValueError("An item cannot be both confirmed and uncertain")
    if any(type(a.since) is not int or a.since < 0 or a.since > now for a in active.values()):
        raise ValueError("Invalid request time")
    if previous is None:
        if not allow_bootstrap:
            raise ValueError("No trusted checkpoint; do not bootstrap silently")
        # Snapshot is the cutover; never send the historical set as new/overdue.
        historical = active.keys() | uncertain
        return (
            [],
            [],
            {
                "version": VERSION,
                "complete_at": now,
                "items": {
                    key: {"since": now, "deferred": True, "new_at": None, "reminded_at": None}
                    for key in historical
                },
            },
        )
    if (
        previous["version"] != VERSION
        or previous["complete_at"] >= now
        or len(previous["items"]) > MAX_ITEMS
    ):
        raise ValueError("Unknown, nonmonotonic or oversized checkpoint")
    old = previous["items"]
    items = {key: dict(old[key]) for key in uncertain if key in old}
    for key, ask in active.items():
        if key in old:
            items[key] = dict(old[key])
        else:
            items[key] = {
                "since": ask.since,
                "deferred": False,
                "new_at": None,
                "reminded_at": None,
            }
    if len(items) > MAX_ITEMS:
        raise ValueError("Checkpoint exceeds maximum")
    order = sorted(active, key=lambda key: (not active[key].blocking, items[key]["since"], key))
    new = [key for key in order if not items[key]["deferred"] and items[key]["new_at"] is None]
    overdue = [
        key
        for key in order
        if not items[key]["deferred"]
        and items[key]["new_at"] is not None
        and now - items[key]["since"] >= HOURS_48
        and (
            items[key]["reminded_at"] is None
            or now - items[key]["reminded_at"] >= REMINDER_INTERVAL
        )
    ]
    new, overdue = new[:NEW_LIMIT], overdue[:OVERDUE_LIMIT]
    for key in new:
        items[key]["new_at"] = now
    for key in overdue:
        items[key]["reminded_at"] = now
    return new, overdue, {"version": VERSION, "complete_at": now, "items": items}
