"""Offline tests for the public two-repo Dependabot freshness pilot."""

import io
import json
import sys
import unittest
import zipfile
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github/scripts/chief"))
import dependabot_freshness as d

CLOCK = datetime(2026, 12, 19, 14, tzinfo=timezone.utc)  # noqa: UP017 - support Python 3.10
STATE = {"repo": "hothsys/delta", "pr": 149, "head": "a" * 40, "base": "b" * 40}
ACTOR = {"login": d.ACTOR, "id": d.ACTOR_ID}
BOT = {"login": d.BOT, "id": d.BOT_ID, "type": "Bot"}
ADMIRAL = {"login": d.ADMIRAL, "id": d.ADMIRAL_ID}


class State:
    def __init__(self):
        self.parent = 0
        self.rows = {}
        self.race = False

    def read(self):
        return self.parent, deepcopy(self.rows)

    def save(self, parent, entries):
        if self.race or parent != self.parent:
            return False
        self.rows = deepcopy(entries)
        self.parent += 1
        return True


class Repo:
    def __init__(self):
        self.clock = CLOCK
        self.reactions = []
        self.comments = []
        self.writes = []
        self.ledger = State()
        self.behind = 2
        self.approval = []
        self.threads = []
        self.bot_commits = True
        self.uncertain = False
        self.repo = {
            "full_name": STATE["repo"],
            "visibility": "public",
            "private": False,
            "archived": False,
            "disabled": False,
            "default_branch": "main",
        }
        self.pr = {
            "id": 1490,
            "number": 149,
            "user": BOT,
            "state": "open",
            "draft": False,
            "locked": False,
            "mergeable": True,
            "mergeable_state": "behind",
            "labels": [],
            "commits": 1,
            "head": {"repo": self.repo, "sha": STATE["head"]},
            "base": {"repo": self.repo, "ref": "main"},
        }

    def __call__(self, path, method="GET", data=None, *, paginate=False, binary=False):
        if method == "POST" and path.endswith("/issues/149/comments"):
            assert self.ledger.rows[d.key(STATE)]["phase"] in ("rebase", "recreate")
            self.writes.append(data["body"])
            if self.uncertain:
                raise d.APIError(None)
            num = len(self.comments) + 1
            item = {
                "id": num,
                "user": ACTOR,
                "created_at": d.stamp(self.clock),
                "body": data["body"],
                "html_url": f"https://github.com/hothsys/delta/pull/149#issuecomment-{num}",
            }
            self.comments.append(item)
            return item
        if path.endswith("/branches/main"):
            return {"commit": {"sha": STATE["base"]}}
        if "/compare/" in path:
            return {"base_commit": {"sha": STATE["base"]}, "behind_by": self.behind}
        if path == "repos/hothsys/delta":
            return self.repo
        if path.endswith("/pulls/149"):
            return self.pr
        if path.startswith("repos/hothsys/delta/pulls?"):
            return [[self.pr]]
        if "/pulls/149/reviews?" in path:
            return [self.approval]
        if "/pulls/149/commits?" in path:
            return [
                [
                    {
                        "id": 2,
                        "sha": STATE["head"],
                        "author": BOT if self.bot_commits else ACTOR,
                        "commit": {"verification": {"verified": True}},
                    }
                ]
            ]
        if "/issues/149/comments?" in path:
            return [self.comments]
        if path.endswith("/issues/comments/1") or path.endswith("/issues/comments/2"):
            return next(item for item in self.comments if path.endswith("/" + str(item["id"])))
        if "/reactions?" in path:
            return [self.reactions]
        if path == "graphql":
            return {
                "data": {
                    "repository": {
                        "pullRequest": {
                            "headRefOid": self.pr["head"]["sha"],
                            "reviewThreads": {
                                "pageInfo": {"hasNextPage": False},
                                "nodes": self.threads,
                            },
                        }
                    }
                }
            }
        raise AssertionError(path)


class FreshnessTests(unittest.TestCase):
    def setUp(self):
        self.api = Repo()
        self.notices = []

    def apply(self, hours=0):
        self.api.clock = CLOCK + timedelta(hours=hours)
        d.process(
            self.api,
            self.api.ledger,
            STATE,
            self.api.clock,
            lambda s, msg: self.notices.append((s, msg)),
        )

    def test_only_exact_public_stale_candidates(self):
        self.assertEqual(d.detect(self.api, STATE["repo"]), [STATE])
        self.assertEqual(d.detect(self.api, "hothsys/sweepr"), [])
        for label in ("hold", "needs-human", "no-chief", "do-not-merge", "on-hold"):
            self.api.pr["labels"] = [{"name": label}]
            self.assertIsNone(d.candidate(self.api, STATE["repo"], 149))
        self.api.pr["labels"] = []
        for field, val in (
            ("draft", True),
            ("locked", True),
            ("state", "closed"),
            ("mergeable", False),
        ):
            original = self.api.pr[field]
            self.api.pr[field] = val
            self.assertIsNone(d.candidate(self.api, STATE["repo"], 149))
            self.api.pr[field] = original
        self.api.behind = 0
        self.assertIsNone(d.candidate(self.api, STATE["repo"], 149))
        self.api.behind = 1
        self.api.repo["visibility"] = "internal"
        self.assertIsNone(d.candidate(self.api, STATE["repo"], 149))

    def test_changes_requested_and_unresolved_excluded(self):
        self.api.approval = [
            {
                "id": 9,
                "state": "CHANGES_REQUESTED",
                "user": {"login": "peer"},
                "author_association": "MEMBER",
            }
        ]
        self.assertIsNone(d.candidate(self.api, STATE["repo"], 149))
        self.api.approval.clear()
        self.api.threads = [{"isResolved": False}]
        self.assertIsNone(d.candidate(self.api, STATE["repo"], 149))

    def test_only_one_rebase_one_recreate_and_one_escalation(self):
        self.apply()
        self.apply(1)
        self.assertEqual(self.api.writes, ["@dependabot rebase"])
        self.apply(2)
        self.apply(3)
        self.assertEqual(self.api.writes, ["@dependabot rebase", "@dependabot recreate"])
        self.apply(4)
        self.apply(6)
        self.assertEqual(self.notices, [(STATE, "no response to recreate")])

    def test_contended_claim_cannot_post(self):
        self.api.ledger.race = True
        self.apply()
        self.assertEqual(self.api.writes, [])
        self.assertEqual(self.api.ledger.rows, {})

    def test_thumbs_up_terminates_even_if_head_does_not_move_yet(self):
        self.apply()
        self.api.reactions = [{"id": 1, "user": BOT, "content": "+1"}]
        self.apply(2)
        self.apply(5)
        self.assertEqual(self.api.writes, ["@dependabot rebase"])
        self.assertEqual(self.api.ledger.rows[d.key(STATE)]["phase"], "done")
        self.assertEqual(self.notices, [])

    def test_human_commits_block_recreate(self):
        self.apply()
        self.api.bot_commits = False
        self.apply(2)
        self.assertEqual(self.api.writes, ["@dependabot rebase"])
        self.assertEqual(len(self.notices), 1)

    def test_uncertain_send_is_not_reissued(self):
        self.api.uncertain = True
        with self.assertRaises(d.APIError):
            self.apply()
        self.apply(1)
        self.apply(2)
        self.assertEqual(self.api.writes, ["@dependabot rebase"])
        self.assertEqual(len(self.notices), 1)

    def test_hold_ends_state_without_posting_again(self):
        self.apply()
        self.api.pr["labels"] = [{"name": "on-hold"}]
        self.apply(2)
        self.apply(4)
        self.assertEqual(self.api.writes, ["@dependabot rebase"])
        self.assertEqual(self.notices, [])

    def test_existing_external_command_prevents_duplicate(self):
        self.api.comments.append(
            {
                "id": 91,
                "user": {"login": "peer"},
                "body": "@dependabot rebase",
                "created_at": d.stamp(CLOCK - timedelta(minutes=3)),
            }
        )
        self.apply()
        self.assertFalse(self.api.writes)

    def test_last_second_ack_stops_recreate(self):
        self.apply()
        orig = d.acknowledged
        calls = []

        def late(*args):
            calls.append(True)
            if len(calls) > 1:
                self.api.reactions = [{"id": 1, "user": BOT, "content": "+1"}]
            return orig(*args)

        with patch.object(d, "acknowledged", side_effect=late):
            self.apply(2)
        self.assertEqual(self.api.writes, ["@dependabot rebase"])

    def test_ledger_ref_update_is_non_force_and_contended_claim_does_not_win(self):
        appended = []

        def api(path, method, data):
            appended.append((path, method, data))
            if path.endswith("/blobs"):
                return {"sha": "a" * 40}
            if path.endswith("/trees"):
                return {"sha": "b" * 40}
            if path.endswith("/commits"):
                return {"sha": "c" * 40}
            raise d.APIError(422)

        ledger = d.Ledger(api)
        with patch.object(ledger, "read", return_value=("e" * 40, {})):
            self.assertFalse(ledger.save("d" * 40, {}))
        self.assertEqual(appended[-2][2]["parents"], ["d" * 40])
        self.assertEqual(appended[-1][1:], ("PATCH", {"sha": "c" * 40, "force": False}))
        with (
            patch.object(ledger, "read", return_value=("d" * 40, {})),
            self.assertRaises(d.APIError),
        ):
            ledger.save("d" * 40, {})

    def test_executor_requires_mindfazer_and_fresh_receipt(self):
        def api(path):
            if path == "user":
                return ACTOR
            if path.endswith("/git/ref/tags/v3"):
                return {"object": {"sha": "c" * 40}}
            raise AssertionError(path)

        with self.assertRaises(ValueError):
            d.execute(lambda _: ADMIRAL, CLOCK)
        with (
            patch.object(
                d.Ledger,
                "read",
                return_value=(
                    None,
                    {
                        d.key(STATE): {"state": STATE, "phase": "rebase"},
                    },
                ),
            ),
            patch.object(d, "receipt", return_value=None),
            patch.object(d, "process") as process,
        ):
            d.execute(api, CLOCK)
            process.assert_not_called()

    def test_authenticated_receipt_pinned_to_exact_shared_workflow(self):
        sha = "c" * 40
        run = {
            "id": 7,
            "created_at": d.stamp(CLOCK),
            "event": "workflow_dispatch",
            "head_branch": "main",
            "head_repository": {"full_name": STATE["repo"]},
            "status": "completed",
            "run_attempt": 1,
            "actor": ADMIRAL,
            "referenced_workflows": [
                {
                    "path": "hothsys/.github/.github/workflows/reusable-chief-sweep.yml@v3",
                    "sha": sha,
                },
            ],
        }
        item = {
            "id": 101,
            "name": d.ARTIFACT,
            "expired": False,
            "size_in_bytes": 250,
            "workflow_run": {"id": 7},
        }
        blob = io.BytesIO()
        with zipfile.ZipFile(blob, "w") as archive:
            archive.writestr("candidates.json", json.dumps([STATE]))

        def api(path, *, binary=False):
            if "chief-sweep.yml/runs" in path:
                return {"workflow_runs": [run]}
            if path.endswith("/zip") and binary:
                return blob.getvalue()
            return {"total_count": 1, "artifacts": [item]}

        self.assertEqual(d.receipt(api, STATE["repo"], sha, CLOCK), [STATE])
        self.assertIsNone(d.receipt(api, STATE["repo"], "d" * 40, CLOCK))
        run["actor"] = ACTOR
        self.assertIsNone(d.receipt(api, STATE["repo"], sha, CLOCK))


if __name__ == "__main__":
    unittest.main()
