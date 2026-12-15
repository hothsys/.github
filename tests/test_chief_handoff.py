import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github/scripts"))
from chief.handoff import COMMAND, handle


class Handoff(unittest.TestCase):
    def attempt(
        self,
        *,
        actor="mindfazer",
        previous="VetchTheSpy",
        live=None,
        body=COMMAND,
        association="MEMBER",
        sender_id=99,
        fail=False,
        issue_kind=None,
    ):
        calls = []
        repo = "hothsys/example"
        issue = {"number": 14, "assignees": [{"login": previous}]}
        if issue_kind:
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
                    "state": "open",
                    "assignees": [{"login": a} for a in (live if live is not None else [previous])],
                }
            if method == "PATCH":
                if fail:
                    raise RuntimeError("fixture rejected")
                return {"assignees": [{"login": actor}]}
            return {}

        handle(event, repo, ("mindfazer", "VetchTheSpy"), api)
        return calls

    def test_only_mutation_is_assigning_author(self):
        _, patch, reply = self.attempt()
        self.assertEqual(patch[1:], ("PATCH", {"assignees": ["mindfazer"]}))
        self.assertIn("VetchTheSpy to mindfazer", reply[2]["body"])

    def test_ineligible_and_stale_requests_never_patch(self):
        for case in (
            {"actor": "stranger"},
            {"association": "NONE"},
            {"sender_id": 43},
            {"previous": "hgosalia"},
            {"live": []},
            {"live": ["stranger"]},
            {"previous": "mindfazer"},
            {"body": "prefix " + COMMAND},
            {"body": "please " + COMMAND + " now"},
            {"body": "- " + COMMAND},
            {"issue_kind": "pr"},
        ):
            with self.subTest(case=case):
                self.assertFalse(any(row[1] == "PATCH" for row in self.attempt(**case)))

    def test_command_on_its_own_line_with_natural_text(self):
        wrapped = "Still taking this fix.\n\n" + COMMAND + "\n\nAction items\n- follow up"
        _, patch, _ = self.attempt(body=wrapped)
        self.assertEqual(patch[1:], ("PATCH", {"assignees": ["mindfazer"]}))

    def test_command_line_tolerates_surrounding_whitespace(self):
        _, patch, _ = self.attempt(body="notes\n  " + COMMAND + "  \n")
        self.assertEqual(patch[1:], ("PATCH", {"assignees": ["mindfazer"]}))

    def test_failed_write_does_not_claim_success(self):
        self.assertIn("could not be verified", self.attempt(fail=True)[-1][2]["body"])


if __name__ == "__main__":
    unittest.main()
