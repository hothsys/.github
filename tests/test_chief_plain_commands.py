import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github/scripts"))
from chief.plain_commands import handle, parse


class PlainCommands(unittest.TestCase):
    def attempt(
        self,
        body,
        *,
        actor="hgosalia",
        association="OWNER",
        state="open",
        labels=(),
        is_pr=False,
        sender_id=99,
    ):
        calls = []
        repo = "hothsys/example"
        issue = {"number": 14}
        if is_pr:
            issue["pull_request"] = {}
        event = {
            "action": "created",
            "repository": {"full_name": repo},
            "issue": issue,
            "comment": {
                "user": {"login": actor, "id": 99},
                "author_association": association,
                "body": body,
            },
            "sender": {"login": actor, "id": sender_id},
        }

        def api(path, method="GET", payload=None):
            calls.append((path, method, payload))
            if method == "GET":
                return {
                    "state": state,
                    "labels": [{"name": name} for name in labels],
                }
            if method == "PATCH":
                return {"state": "closed", "state_reason": payload["state_reason"]}
            return {}

        handle(event, repo, ["mindfazer", "VetchTheSpy"], api)
        return calls

    def replies(self, calls):
        return [c[2]["body"] for c in calls if c[1] == "POST"]

    def test_parse_fixed_list_only(self):
        self.assertEqual(parse("@admiral-worlock move to backlog"), ("lane", "Backlog"))
        self.assertEqual(parse("@admiral-worlock move this to backlog."), ("lane", "Backlog"))
        self.assertEqual(parse("@admiral-worlock close this"), ("close", "completed"))
        self.assertEqual(
            parse("@admiral-worlock close this as not planned"),
            ("close", "not_planned"),
        )
        for word, lane in (
            ("ready", "Ready"),
            ("blocked", "Blocked"),
            ("done", "Done"),
            ("in progress", "In Progress"),
            ("in-review", "In Review"),
        ):
            self.assertEqual(parse(f"@admiral-worlock move to {word}"), ("lane", lane))
            self.assertEqual(parse(f"@admiral-worlock move this to {word}"), ("lane", lane))
        self.assertIsNone(parse("please @admiral-worlock close this now"))
        self.assertIsNone(parse("> @admiral-worlock close this"))
        # First line only, single spaces, as the workflow routes it: a
        # phrase anywhere else reaches the respond job instead.
        self.assertIsNone(parse("thanks\n@admiral-worlock close this"))
        self.assertIsNone(parse("@admiral-worlock  close this"))
        self.assertIsNone(parse(" @admiral-worlock close this"))
        self.assertEqual(
            parse("@admiral-worlock move to ready\nmore detail"), ("lane", "Ready")
        )

    def test_lane_phrase_replies_and_board_applies(self):
        calls = self.attempt("@admiral-worlock move to backlog")
        self.assertFalse(any(c[1] == "PATCH" for c in calls))
        self.assertIn("Moving this card to Backlog", self.replies(calls)[0])

    def test_near_miss_first_line_gets_a_reply_not_silence(self):
        for body in (
            "@admiral-worlock close this as a duplicate",
            "@admiral-worlock move to backlog once Pillow is out",
            "@admiral-worlock move this to someday",
        ):
            with self.subTest(body=body):
                calls = self.attempt(body)
                self.assertFalse(any(c[1] == "PATCH" for c in calls))
                reply = self.replies(calls)[0]
                self.assertIn("Not applied: that is not an exact plain phrase", reply)
                self.assertIn("move to <lane>", reply)
        # A phrase on a later line is not this handler's: no reply here,
        # the respond job answers it.
        self.assertEqual(self.attempt("thanks\n@admiral-worlock close this"), [])

    def test_move_to_ready_replies_with_that_lane(self):
        calls = self.attempt("@admiral-worlock move to ready")
        self.assertIn("Moving this card to Ready", self.replies(calls)[0])
        calls = self.attempt("@admiral-worlock move to ready", labels=["needs-human"])
        reply = self.replies(calls)[0]
        self.assertIn("Not applied yet", reply)
        self.assertIn("move to Ready applies", reply)

    def test_lane_phrase_blocked_by_needs_human_explains(self):
        calls = self.attempt("@admiral-worlock move this to backlog", labels=["needs-human"])
        reply = self.replies(calls)[0]
        self.assertIn("Not applied yet", reply)
        self.assertIn("needs-human", reply)
        self.assertIn("Remove that label", reply)

    def test_close_phrases_close_with_reason(self):
        calls = self.attempt("@admiral-worlock close this")
        patch = next(c for c in calls if c[1] == "PATCH")
        self.assertEqual(patch[2], {"state": "closed", "state_reason": "completed"})
        calls = self.attempt("@admiral-worlock close this as not planned")
        patch = next(c for c in calls if c[1] == "PATCH")
        self.assertEqual(patch[2], {"state": "closed", "state_reason": "not_planned"})
        self.assertIn("Closed as not planned", self.replies(calls)[0])

    def test_untrusted_bot_quoted_and_unlisted_do_nothing(self):
        for kwargs in (
            {"actor": "stranger", "association": "NONE"},
            {"actor": "admiral-worlock[bot]", "association": "MEMBER"},
            {"sender_id": 43},
        ):
            with self.subTest(kwargs=kwargs):
                self.assertEqual(self.attempt("@admiral-worlock close this", **kwargs), [])
        self.assertEqual(self.attempt("> @admiral-worlock close this"), [])
        self.assertEqual(self.attempt("@admiral-worlock close it please"), [])

    def test_not_applied_replies_say_why(self):
        calls = self.attempt("@admiral-worlock close this", state="closed")
        self.assertIn("already closed", self.replies(calls)[0])
        calls = self.attempt("@admiral-worlock move to backlog", state="closed")
        self.assertIn("Reopen the issue first", self.replies(calls)[0])
        calls = self.attempt("@admiral-worlock close this", is_pr=True)
        self.assertIn("not pull requests", self.replies(calls)[0])
        self.assertFalse(any(c[1] == "PATCH" for c in calls))


if __name__ == "__main__":
    unittest.main()
