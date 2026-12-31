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
        self.assertEqual(
            parse("@admiral-worlock move this to backlog."), ("lane", "Backlog")
        )
        self.assertEqual(parse("@admiral-worlock close this"), ("close", "completed"))
        self.assertEqual(
            parse("@admiral-worlock close this as not planned"),
            ("close", "not_planned"),
        )
        self.assertIsNone(parse("@admiral-worlock move to ready"))
        self.assertIsNone(parse("please @admiral-worlock close this now"))
        self.assertIsNone(parse("> @admiral-worlock close this"))

    def test_lane_phrase_replies_and_board_applies(self):
        calls = self.attempt("@admiral-worlock move to backlog")
        self.assertFalse(any(c[1] == "PATCH" for c in calls))
        self.assertIn("Moving this card to Backlog", self.replies(calls)[0])

    def test_lane_phrase_blocked_by_needs_human_explains(self):
        calls = self.attempt(
            "@admiral-worlock move this to backlog", labels=["needs-human"]
        )
        reply = self.replies(calls)[0]
        self.assertIn("Not applied yet", reply)
        self.assertIn("needs-human", reply)
        self.assertIn("Remove that label", reply)

    def test_close_phrases_close_with_reason(self):
        calls = self.attempt("@admiral-worlock close this")
        patch = next(c for c in calls if c[1] == "PATCH")
        self.assertEqual(
            patch[2], {"state": "closed", "state_reason": "completed"}
        )
        calls = self.attempt("@admiral-worlock close this as not planned")
        patch = next(c for c in calls if c[1] == "PATCH")
        self.assertEqual(
            patch[2], {"state": "closed", "state_reason": "not_planned"}
        )
        self.assertIn("Closed as not planned", self.replies(calls)[0])

    def test_untrusted_bot_quoted_and_unlisted_do_nothing(self):
        for kwargs in (
            {"actor": "stranger", "association": "NONE"},
            {"actor": "admiral-worlock[bot]", "association": "MEMBER"},
            {"sender_id": 43},
        ):
            with self.subTest(kwargs=kwargs):
                self.assertEqual(
                    self.attempt("@admiral-worlock close this", **kwargs), []
                )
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
