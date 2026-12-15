"""Mock the search and thread reads; never call GitHub from these tests."""

import io
import textwrap
import unittest
import urllib.error
from pathlib import Path

workflow = Path(__file__).resolve().parents[1] / ".github/workflows/board-sweep.yml"
source = workflow.read_text().split("python3 - <<'PY'\n", 1)[1].rsplit("          PY\n", 1)[0]
functions = {"__name__": "board_sweep_fixture"}
exec(compile(textwrap.dedent(source), str(workflow), "exec"), functions)

REPO = "https://api.github.com/repos/hothsys/example"
INVENTORY = [{"full_name": "hothsys/example", "id": 4, "private": False, "visibility": "public"}]


def candidate(n, pr=False):
    item = {"repository_url": REPO, "node_id": f"I_{n}", "number": n, "title": f"Fixture [{n}]"}
    if pr:
        item["pull_request"] = {}
    return item


def comment(n, login, body, minimized=False):
    return {"databaseId": n, "author": {"login": login}, "body": body, "isMinimized": minimized}


def thread(n, comments=(), earlier=False, body="", visibility="PUBLIC", lane="ready"):
    return {
        "id": f"I_{n}",
        "state": "OPEN",
        "author": {"login": "VetchTheSpy"},
        "body": body,
        "repository": {"visibility": visibility, "nameWithOwner": "hothsys/example"},
        "projectItems": {
            "nodes": [{"project": {"id": "operations"}, "fieldValueByName": {"optionId": lane}}],
            "pageInfo": {"hasNextPage": False},
        },
        "comments": {"nodes": list(comments), "pageInfo": {"hasPreviousPage": earlier}},
    }


class BoardSweepSummary(unittest.TestCase):
    def render(self, data):
        output = io.StringIO()
        functions["write_summary"](data, output)
        return output.getvalue()

    def run_sweep(
        self, reviews, inputs, histories, total=None, incomplete=False, done=(), done_error=False
    ):
        calls, pacing = [], []

        def read(path, params):
            calls.append((path, params))
            if path == functions["DONE_PATH"]:
                if done_error:
                    raise ValueError("pagination could not be verified")
                return [
                    {"content_type": "Issue", "content": {"state": "open", "node_id": i}}
                    for i in done
                ]
            if path == "/graphql":
                return {"data": {"nodes": [histories[i] for i in params["variables"]["ids"]]}}
            if path.startswith("/orgs/"):
                return INVENTORY
            if "review-requested:" in params["q"]:
                return {"total_count": len(reviews), "items": reviews}
            return {
                "total_count": len(inputs) if total is None else total,
                "items": inputs,
                "incomplete_results": incomplete,
            }

        data = functions["report"](read, "slot", lambda: pacing.append(True))
        self.assertEqual(len(pacing), len(calls) - 1)
        return data, calls

    def test_actions_only_open_answered_reopened_and_pending_review(self):
        ask = comment(91, "VetchTheSpy", "@mindfazer, please check this.")
        response = comment(
            92,
            "mindfazer",
            "Reviewed https://github.com/hothsys/example/issues/1#issuecomment-91. Tests passed.",
        )
        unrelated = comment(93, "VetchTheSpy", "Thanks for looking; I will handle it.")
        reopened = comment(
            94, "VetchTheSpy", "## Action items\n- [ ] mindfazer: re-review the new patch."
        )
        scenarios = [
            thread(1, [ask, response, unrelated]),
            thread(2, [ask, response, reopened]),
            thread(3, [response]),
            thread(4, [unrelated]),
            thread(5, [ask]),
            thread(6, [response, comment(95, "VetchTheSpy", "I updated the other file.")]),
        ]
        reviews = [candidate(3, True), candidate(5, True)]
        inputs = [candidate(i, i in (3, 5)) for i in range(1, 7)]
        data, calls = self.run_sweep(reviews, inputs, {t["id"]: t for t in scenarios})
        self.assertEqual(data["state"], "complete")
        self.assertEqual(
            [(r["number"], r["signals"]) for r in data["items"]],
            [(2, ["input"]), (3, ["review"]), (5, ["review", "input"])],
        )
        self.assertEqual(
            [p for p, _ in calls],
            [
                "/search/issues",
                "/search/issues",
                "/orgs/hothsys/repos",
                functions["DONE_PATH"],
                "/graphql",
            ],
        )
        self.assertEqual(calls[1][1]["per_page"], 100)
        self.assertEqual(calls[1][1]["sort"], "updated")
        self.assertNotIn("updated:", calls[1][1]["q"])
        out = self.render(data)
        for text in (
            "Review requested (2)",
            "Input requested (1)",
            "Pull Requests",
            "Issues",
            "also asked for input",
            "#issuecomment-94",
            "Fixture &#91;2&#93;",
        ):
            self.assertIn(text, out)
        self.assertNotIn(
            "Reviewed https://github.com/hothsys/example/issues/1#issuecomment-91. Tests passed.",
            out,
        )
        self.assertEqual(out.splitlines()[-1], "Activity sweep complete")

    def test_unreliable_or_nondirected_text_is_not_a_fresh_ask(self):
        for text in (
            "Could you check this?",
            "Thanks @mindfazer for the feedback.",
            "> @mindfazer: check this",
            "```\n@mindfazer: review this\n```",
            "mindfazer: thanks for the review",
        ):
            with self.subTest(text=text):
                self.assertFalse(functions["directed_ask"](text))
        self.assertTrue(
            functions["directed_ask"]("## Action Items\n- **@mindfazer:** review the patch")
        )

    def test_fyi_vs_answer_and_acknowledgment(self):
        n = 1
        link = "https://github.com/hothsys/example/issues/1#issuecomment-91"
        fyi = comment(90, "VetchTheSpy", "@mindfazer FYI: Can you believe CI finished already?")
        question = comment(91, "VetchTheSpy", "@mindfazer, can you confirm the build passed?")
        for response, expected in (
            ("Got it, I will look. " + link, "outstanding"),
            ("Reviewed a different PR; tests passed.", "unclear"),
            ("Confirmed the build passed. " + link, "answered"),
            ("> @mindfazer, can you confirm the build passed?\nConfirmed, it passed.", "answered"),
        ):
            with self.subTest(response=response):
                item = thread(n, [question, comment(92, "mindfazer", response)])
                self.assertEqual(functions["outstanding"](item, link.split("#")[0])[0], expected)
        self.assertEqual(functions["outstanding"](thread(n, [fyi]), link.split("#")[0])[0], "none")
        for text in (
            "@mindfazer FYI: please see the notes.",
            "@mindfazer was on the PR. Can Vetch check this?",
            "Thanks @mindfazer for checking. @VetchTheSpy please review.",
        ):
            self.assertFalse(functions["directed_ask"](text), text)

    def test_current_head_formal_review_answers_only_the_review_request(self):
        url = "https://github.com/hothsys/example/pull/1"
        ask = comment(91, "VetchTheSpy", "@mindfazer: review the patch")
        ask["createdAt"] = "2026-12-14T16:00:00Z"
        item = thread(1, [ask])
        item["headRefOid"] = "current"
        item["reviews"] = {
            "nodes": [
                {
                    "commit": {"oid": "current"},
                    "state": "CHANGES_REQUESTED",
                    "submittedAt": "2026-12-14T16:10:00Z",
                    "author": {"login": "mindfazer"},
                }
            ]
        }
        self.assertEqual(functions["outstanding"](item, url)[0], "answered")
        item["headRefOid"] = "newer"
        self.assertEqual(functions["outstanding"](item, url)[0], "outstanding")
        item["headRefOid"] = "current"
        item["comments"]["nodes"].append(
            comment(92, "VetchTheSpy", "@mindfazer, can you confirm the release plan?")
        )
        self.assertEqual(functions["outstanding"](item, url)[0], "outstanding")

    def test_search_and_history_bounds_are_honest(self):
        histories = {
            f"I_{i}": thread(i, [comment(91, "VetchTheSpy", "@mindfazer: review")])
            for i in range(1, 102)
        }
        # The first returned row stands for the newest update. Later old rows
        # cannot displace it, but exceeding the budget makes the report partial.
        for count, total, incomplete, state in (
            (33, 33, False, "complete"),
            (51, 51, False, "partial"),
            (100, 101, False, "partial"),
            (4, 4, True, "partial"),
        ):
            with self.subTest(count=count, total=total, incomplete=incomplete):
                inputs = [candidate(i) for i in range(1, count + 1)]
                data, calls = self.run_sweep([], inputs, histories, total, incomplete)
                self.assertEqual(data["state"], state)
                self.assertEqual(len(calls[4][1]["variables"]["ids"]), min(count, 50))
                self.assertEqual(data["items"][0]["number"], 1)
                self.assertEqual(
                    "Activity sweep complete" in self.render(data), state == "complete"
                )
        hist = thread(1, [comment(91, "VetchTheSpy", "Unrelated update")], earlier=True)
        data, _ = self.run_sweep([], [candidate(1)], {"I_1": hist})
        self.assertEqual(data["state"], "partial")
        self.assertIn("history budget", self.render(data))
        self.assertEqual(data["items"], [])

    def test_privacy_and_lookup_failure_never_emit_unverified_inputs(self):
        for bad in (None, thread(1, visibility="PRIVATE"), thread(2)):
            with self.subTest(bad=bool(bad)):
                data, _ = self.run_sweep(
                    [candidate(3, True)], [candidate(1)], {"I_1": bad, "I_3": thread(3)}
                )
                self.assertEqual(data["state"], "partial")
                self.assertEqual([r["number"] for r in data["items"]], [3])
        for status in (401, 403, 429, 500):
            with self.subTest(status=status):
                attempts = []

                def read(*_, attempts=attempts, status=status):
                    attempts.append(True)
                    raise urllib.error.HTTPError(None, status, "fixture response detail", {}, None)

                data = functions["report"](read, "slot", lambda: self.fail("unexpected pacing"))
                out = self.render(data)
                self.assertEqual(attempts, [True])
                self.assertEqual(data["state"], "partial")
                self.assertIn(f"review: HTTP {status}; no retry", out)
                self.assertNotIn("fixture response detail", out)

    def test_directed_admiral_nudge_appears_until_answered_except_done(self):
        nudge = comment(
            101,
            "admiral-worlock[bot]",
            "No activity for about 3 hours. @mindfazer, please post a short status.",
        )
        reply = comment(
            102,
            "mindfazer",
            "Status: blocked on review. https://github.com/hothsys/example/issues/3#issuecomment-101",
        )
        other = comment(103, "admiral-worlock[bot]", "@VetchTheSpy, please check CI.")
        histories = {
            "I_1": thread(1, [nudge]),
            "I_2": thread(2, [nudge]),
            "I_3": thread(3, [nudge, reply, other]),
        }
        inputs = [candidate(i) for i in (1, 2, 3)]
        data, calls = self.run_sweep([candidate(4, True)], inputs, histories, done=("I_1", "I_4"))
        self.assertEqual(len(calls), 5)
        self.assertEqual(calls[3][1], {"q": "status:Done is:open", "per_page": 100})
        self.assertEqual([r["number"] for r in data["items"]], [2])
        self.assertEqual(data["state"], "complete")
        data, calls = self.run_sweep([], inputs, histories, done_error=True)
        self.assertEqual(len(calls), 4)
        self.assertEqual(data["items"], [])
        self.assertEqual(data["state"], "partial")
        self.assertIn("Done status unavailable", self.render(data))
        self.assertNotIn("Activity sweep complete", self.render(data))

    def test_digest_cutover_failure_and_later_delivery(self):
        import sys

        script_path = str(workflow.parents[1] / "scripts")
        sys.path.insert(0, script_path)
        try:
            row = {
                "signals": ["input"],
                "key_prefix": "x/",
                "head": None,
                "anchor": 1,
                "time": None,
                "comment_time": None,
                "blocking": False,
            }
            first = {"items": [row], "state": "complete"}
            checkpoint = functions["build_digest"](first, None, 100, allow_bootstrap=True)
            self.assertEqual(first["new_rows"], [])
            changed = {**row, "anchor": 2}
            failure = {"items": [changed], "state": "partial"}
            self.assertIsNone(functions["build_digest"](failure, checkpoint, 200))
            complete = {"items": [changed], "state": "complete"}
            following = functions["build_digest"](complete, checkpoint, 300)
            self.assertEqual(complete["new_rows"][0][0]["anchor"], 2)
            repeat = {"items": [changed], "state": "complete"}
            functions["build_digest"](repeat, following, 400)
            self.assertEqual(repeat["new_rows"], [])
        finally:
            sys.path.remove(script_path)

    def test_empty_and_failed(self):
        for state, warnings, expected in (
            ("complete", [], "No pending review requests or directed input found."),
            ("failed", ["Fixture failure"], "Sweep failed. No results verified."),
        ):
            out = self.render({"state": state, "items": [], "warnings": warnings})
            self.assertIn(expected, out)
            self.assertEqual("Activity sweep complete" in out, state == "complete")


if __name__ == "__main__":
    unittest.main()
