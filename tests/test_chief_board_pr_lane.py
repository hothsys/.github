"""PR lanes require current-head merge evidence (#628). No network."""

import importlib.util
import pathlib
import sys

root = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root / ".github/scripts"))
spec = importlib.util.spec_from_file_location(
    "chief_board", root / ".github/scripts/chief/board.py"
)
b = importlib.util.module_from_spec(spec)
spec.loader.exec_module(b)
fails = 0


def check(name, a, e):
    global fails
    if a == e:
        print("ok  ", name)
    else:
        print("FAIL", name, a, e)
        fails += 1


HEAD = "a" * 40
OTHER = "b" * 40


def pr(state="OPEN", draft=False, head=HEAD, reviews=(), rollup="SUCCESS"):
    return {
        "number": 9,
        "state": state,
        "isDraft": draft,
        "headRefOid": head,
        "latestReviews": {
            "nodes": [{"state": s, "commit": {"oid": c}} for s, c in reviews]
        },
        "commits": {
            "nodes": [
                {"commit": {"statusCheckRollup": {"state": rollup} if rollup else None}}
            ]
        },
    }


READY = [("APPROVED", HEAD)]

check("head approval with green checks is Blocked", b.lane_for_pr(pr(reviews=READY)), "Blocked")
check(
    "stale approval after a new push returns to In Review",
    b.lane_for_pr(pr(head=OTHER, reviews=READY)),
    "In Review",
)
check(
    "re-approval on the new head is Blocked again",
    b.lane_for_pr(pr(head=OTHER, reviews=[("APPROVED", OTHER)])),
    "Blocked",
)
check(
    "head approval with a failing required check is In Review",
    b.lane_for_pr(pr(reviews=READY, rollup="FAILURE")),
    "In Review",
)
check(
    "head approval with pending checks is In Review",
    b.lane_for_pr(pr(reviews=READY, rollup="PENDING")),
    "In Review",
)
check(
    "head approval with an expected rollup is In Review",
    b.lane_for_pr(pr(reviews=READY, rollup="EXPECTED")),
    "In Review",
)
check(
    "head approval with no rollup at all is In Review",
    b.lane_for_pr(pr(reviews=READY, rollup=None)),
    "In Review",
)
check(
    "a requested change blocks even with a head approval and green checks",
    b.lane_for_pr(pr(reviews=[("APPROVED", HEAD), ("CHANGES_REQUESTED", HEAD)])),
    "In Review",
)
check(
    "a draft with head approval and green checks stays In Review",
    b.lane_for_pr(pr(draft=True, reviews=READY)),
    "In Review",
)
check("a merged PR is Done", b.lane_for_pr(pr(state="MERGED", reviews=READY)), "Done")
check("a closed PR is Done", b.lane_for_pr(pr(state="CLOSED", reviews=READY)), "Done")
check(
    "no reviews with green checks is In Review",
    b.lane_for_pr(pr()),
    "In Review",
)

print("failures:", fails)
sys.exit(1 if fails else 0)
