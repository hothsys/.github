"""Run the hosted adapter with local fixtures; never call GitHub from these tests."""

import io
import textwrap
import unittest
from collections import Counter
from pathlib import Path

workflow = Path(__file__).resolve().parents[1] / ".github/workflows/board-sweep.yml"
source = workflow.read_text().split("python3 - <<'PY'\n", 1)[1].rsplit("          PY\n", 1)[0]
functions = {"__name__": "board_sweep_fixture"}
exec(compile(textwrap.dedent(source), str(workflow), "exec"), functions)

REPO = "https://api.github.com/repos/hothsys/example"
STAMP = "2026-12-14T16:00:00Z"
ASK = "## Action Items\n- [ ] mindfazer: Confirm the fix."
INVENTORY = [{"full_name": "hothsys/example", "id": 4, "private": False, "visibility": "public"}]


def candidate(n, body="", comments=0, pr=False):
    item = {
        "repository_url": REPO,
        "node_id": f"I_{n}",
        "number": n,
        "title": f"Fixture [{n}]",
        "state": "open",
        "user": {"login": "VetchTheSpy"},
        "body": body,
        "created_at": STAMP,
        "comments": comments,
    }
    if pr:
        item["pull_request"] = {}
    return item


def comment(thread, n, login, body, minimized=None):
    return {
        "id": n,
        "user": {"login": login},
        "body": body,
        "minimized": minimized,
        "created_at": STAMP,
        "issue_url": f"{REPO}/issues/{thread}",
    }


def pull(n, head="abc", reviewers=("mindfazer",)):
    return {
        "node_id": f"I_{n}",
        "number": n,
        "base": {"repo": {"visibility": "public", "full_name": "hothsys/example"}},
        "head": {"sha": head},
        "state": "open",
        "requested_reviewers": [{"login": r} for r in reviewers],
    }


class BoardSweepSummary(unittest.TestCase):
    def run_sweep(self, inputs=(), reviews=(), responses=None, done=(), incomplete=False, remaining=50):
        calls = Counter()
        responses = responses or {}

        def read(path, params):
            calls[path] += 1
            if path == "/search/issues":
                is_review = "review-requested:" in params["q"]
                if not is_review:
                    self.assertIn("mindfazer in:body,comments", params["q"])
                    self.assertNotIn("mentions:", params["q"])
                items = list(reviews if is_review else inputs)
                return dict(items=items, total_count=len(items), incomplete_results=incomplete)
            if path == "/orgs/hothsys/repos":
                return INVENTORY
            if path == functions["DONE_PATH"]:
                self.assertEqual(params, {"q": "status:Done is:open", "per_page": 100})
                return [
                    row
                    if isinstance(row, dict)
                    else dict(content_type="Issue", content=dict(state="open", node_id=row))
                    for row in done
                ]
            if path == "/rate_limit":
                return {"resources": {"core": {"remaining": remaining}}}
            return responses[path]

        return functions["report"](read, "slot", lambda: None), calls

    def render(self, data):
        output = io.StringIO()
        functions["write_summary"](data, output)
        return output.getvalue()

    def test_only_structured_checkbox_or_admiral_nudge(self):
        ask_text = functions["ask_text"]
        self.assertTrue(ask_text(ASK))
        self.assertTrue(ask_text(ASK.replace("mindfazer", "@mindfazer")))
        nudge = "No activity for about 3 hours. @mindfazer, please post a short status."
        self.assertTrue(ask_text(nudge, "admiral-worlock[bot]"))
        for text in (
            nudge,
            "@mindfazer: Confirm the fix.",
            "- [ ] mindfazer: Confirm the fix.",
            "## Action Items\n### Details\n- [ ] mindfazer: Confirm the fix.",
            "## Action Items\n- [ ] mindfazer: FYI, the build passed.",
            "## Action Items\n- [ ] mindfazer-team: Confirm the fix.",
            "## Action Items\n- [x] mindfazer: Confirm the fix.",
            "```md\n" + ASK + "\n```",
            "> ## Action Items\n> - [ ] mindfazer: Confirm the fix.",
        ):
            with self.subTest(text=text):
                self.assertFalse(ask_text(text))
        self.assertFalse(ask_text("@mindfazer: FYI", "admiral-worlock[bot]"))

    def test_h2_and_h3_actions_reach_the_sweep(self):
        for level in (2, 3):
            for recipient in ("mindfazer", "@mindfazer"):
                with self.subTest(level=level, recipient=recipient):
                    body = f"{'#' * level} Action Items\n- [ ] {recipient}: Confirm the fix."
                    out, _ = self.run_sweep(
                        inputs=[candidate(1, comments=1), candidate(2, body)],
                        responses={
                            "/repos/hothsys/example/issues/1/comments": [
                                comment(1, 90, "VetchTheSpy", body)
                            ]
                        },
                    )
                    self.assertEqual(out["state"], "complete")
                    self.assertEqual(sorted(item["number"] for item in out["items"]), [1, 2])

    def test_h3_does_not_expand_the_block_or_accept_examples(self):
        ask = "- [ ] @mindfazer: Confirm the fix."
        for text in (
            f"# Action Items\n{ask}",
            f"#### Action Items\n{ask}",
            f"### Action Items\n### Details\n{ask}",
            f"### Action Items\n## Details\n{ask}",
            f"### Action Items\n#### Details\n{ask}",
            f"### Action Items\n{ask.replace('[ ]', '[x]')}",
            "### Action Items\n@mindfazer: Confirm the fix.",
            f"> ### Action Items\n> {ask}",
            f"```md\n### Action Items\n{ask}\n```",
            f"### Action Items\n~~~md\n{ask}\n~~~",
        ):
            with self.subTest(text=text):
                self.assertFalse(functions["ask_text"](text))

    def test_bare_discovery_done_and_acknowledgment(self):
        first, done, answered, minimized = 1, 2, 3, 4
        out, calls = self.run_sweep(
            inputs=[
                candidate(first, ASK, 1),
                candidate(done, ASK),
                candidate(answered, ASK, 1),
                candidate(minimized, "", 1),
            ],
            responses={
                "/repos/hothsys/example/issues/1/comments": [
                    comment(1, 90, "mindfazer", "Got it.")
                ],
                "/repos/hothsys/example/issues/3/comments": [
                    comment(3, 91, "mindfazer", "Confirmed, the build passed.")
                ],
                "/repos/hothsys/example/issues/4/comments": [
                    comment(4, 92, "VetchTheSpy", ASK, True)
                ],
            },
            done=("I_2",),
        )
        self.assertEqual(out["state"], "complete")
        self.assertEqual([item["number"] for item in out["items"]], [1])
        self.assertEqual(calls["/repos/hothsys/example/issues/2/comments"], 0)

    def test_review_is_anchored_to_the_current_head(self):
        item = candidate(1, pr=True)
        for reviewed_head, expected in [("abc", []), ("older", [["review"]])]:
            out, _ = self.run_sweep(
                reviews=[item],
                responses={
                    "/repos/hothsys/example/pulls/1": pull(1),
                    "/repos/hothsys/example/pulls/1/reviews": [
                        {
                            "user": {"login": "mindfazer"},
                            "state": "APPROVED",
                            "commit_id": reviewed_head,
                        }
                    ],
                },
            )
            self.assertEqual(out["state"], "complete")
            self.assertEqual([item["signals"] for item in out["items"]], expected)

    def test_ambiguous_threads_linked_with_reasons_but_not_counted_as_waiting(self):
        nudge = "No activity for about 3 hours. @mindfazer, please post a short status."
        condition = "## Action Items\n- [ ] mindfazer: Review the PR when it opens."
        out, _ = self.run_sweep(
            inputs=[candidate(1, comments=3), candidate(2, condition), candidate(3, ASK, 2)],
            responses={
                "/repos/hothsys/example/issues/1/comments": [
                    comment(1, 1, "admiral-worlock[bot]", nudge),
                    comment(1, 2, "mindfazer", "Status: parked."),
                    comment(1, 3, "admiral-worlock[bot]", nudge),
                ],
                "/repos/hothsys/example/issues/3/comments": [
                    comment(3, 4, "VetchTheSpy", "Unrelated note."),
                    comment(3, 5, "mindfazer", "Confirmed a different build passed."),
                ],
            },
        )
        self.assertEqual(out["state"], "complete")
        self.assertEqual(out["items"], [])
        self.assertEqual(len(out["uncertain"]), 3)
        out.update(new_rows=[], overdue_rows=[], bootstrap=True)
        rendered = self.render(out)
        self.assertIn("#### Needs a closer look", rendered)
        self.assertIn("No new action is assigned by these flags.", rendered)
        for n, reason in enumerate(
            (
                "Admiral repeated a nudge after a status reply.",
                "The request depends on a later event.",
                "A substantive reply could not be matched to this request.",
            ),
            1,
        ):
            self.assertIn(
                f"[example #{n}](https://github.com/hothsys/example/issues/{n}) | {reason}",
                rendered,
            )
        self.assertNotIn("New requests", rendered)
        self.assertNotIn("Still waiting", rendered)

    def test_verified_closed_done_row_skipped_and_open_row_processed(self):
        closed_pr = dict(
            content_type="PullRequest",
            content=dict(state="closed", node_id="PR_closed"),
        )
        out, _ = self.run_sweep(
            inputs=[candidate(1, ASK), candidate(2, ASK)],
            done=(closed_pr, "I_2"),
        )
        self.assertEqual(out["state"], "complete")
        self.assertEqual([item["number"] for item in out["items"]], [1])

    def test_malformed_or_unknown_done_row_publishes_nothing(self):
        bad_rows = (
            dict(content_type="PullRequest", content=dict(node_id="PR_no_state")),
            dict(content_type="Issue", content=dict(state="archived", node_id="I_9")),
            dict(content_type="Issue", content=dict(state="closed", node_id="")),
            dict(content_type="DraftIssue", content=dict(state="closed", node_id="D_1")),
            dict(content_type="Issue", content=None),
        )
        for row in bad_rows:
            with self.subTest(row=row):
                out, _ = self.run_sweep(inputs=[candidate(1, ASK)], done=(row,))
                self.assertEqual(out["state"], "partial")
                self.assertIn("No report or checkpoint was published", self.render(out))
                self.assertNotIn("Fixture", self.render(out))

    def test_partial_does_not_publish_items(self):
        for item in (candidate(1, ASK, -1), candidate(1, ASK, 1)):
            out, _ = self.run_sweep(inputs=[item])
            self.assertEqual(out["state"], "partial")
            self.assertIn("No report or checkpoint was published", self.render(out))
            self.assertIn("No requests were verified in this partial scan", self.render(out))
            self.assertNotIn("Activity sweep complete", self.render(out))
            self.assertNotIn("Fixture", self.render(out))

    def test_long_discussion_is_linked_and_checkpoint_advances(self):
        long = candidate(1, ASK, comments=41, pr=True)
        ordinary = candidate(2, ASK, comments=40)
        rows = [comment(2, n, "VetchTheSpy", "Context") for n in range(1, 41)]
        out, calls = self.run_sweep(
            inputs=[long, ordinary], reviews=[long], responses={
                "/repos/hothsys/example/issues/2/comments": rows,
                "/repos/hothsys/example/pulls/1": pull(1),
                "/repos/hothsys/example/pulls/1/reviews": [],
            },
        )
        self.assertEqual(out["state"], "complete")
        self.assertEqual(out["warnings"], [])
        self.assertNotIn("/repos/hothsys/example/issues/1/comments", calls)
        self.assertEqual(calls["/repos/hothsys/example/issues/2/comments"], 1)
        self.assertEqual([(row["number"], row["signals"]) for row in out["items"]],
                         [(1, ["review"]), (2, ["input"])])
        prefix = functions["item_prefix"](long["node_id"])
        old_input, old_review = prefix + "input/99", prefix + "review/old"
        state = {"since": 100, "deferred": False, "new_at": 110, "reminded_at": None}
        previous = {"version": 1, "complete_at": 150, "items": {old_input: state, old_review: state}}
        now = 1800000000
        out["now"] = now
        checkpoint = functions["build_digest"](out, previous, now)
        self.assertEqual(checkpoint["complete_at"], now)
        self.assertEqual(checkpoint["items"][old_input], state)
        self.assertNotIn(old_review, checkpoint["items"])
        summary = self.render(out)
        self.assertIn("[example #1](https://github.com/hothsys/example/pull/1) | Too long, check directly", summary)
        self.assertIn("Activity sweep complete", summary)
        self.assertNotIn("checkpoint not advanced", summary)

    def test_long_thread_does_not_clear_independent_partial_state(self):
        long = candidate(1, comments=41)
        malformed = candidate(2, comments=True)
        out, calls = self.run_sweep(inputs=[long, malformed])
        self.assertEqual(out["state"], "partial")
        self.assertNotIn("/repos/hothsys/example/issues/1/comments", calls)
        self.assertIsNone(functions["build_digest"](out, None, 100, allow_bootstrap=True))
        self.assertIn("Too long, check directly", self.render(out))
        self.assertIn("No report or checkpoint was published", self.render(out))

    def test_comment_inventory_change_defers_only_that_thread(self):
        import sys

        sys.path.insert(0, str(workflow.parents[1] / "scripts"))
        self.addCleanup(sys.path.pop, 0)
        earlier = candidate(1, comments=1)
        changed = candidate(2, comments=1, pr=True)
        later = candidate(3, comments=1)
        prefix = "/repos/hothsys/example/issues"
        responses = {
            f"{prefix}/1/comments": [comment(1, 80, "VetchTheSpy", ASK)],
            f"{prefix}/2/comments": [
                comment(2, 81, "VetchTheSpy", ASK),
                comment(2, 82, "mindfazer", "Reply posted after search."),
            ],
            f"{prefix}/3/comments": [comment(3, 83, "VetchTheSpy", ASK)],
        }
        for reviews in ([], [changed]):
            with self.subTest(formal_review=bool(reviews)):
                out, calls = self.run_sweep(inputs=[earlier, changed, later], reviews=reviews, responses=responses)
                self.assertEqual(out["state"], "partial")
                self.assertEqual([row["number"] for row in out["items"]], [1, 3])
                self.assertEqual([calls[path] for path in responses], [1, 1, 1])
                if not reviews:
                    self.assertEqual(list(calls)[-3:], list(responses))
                self.assertNotIn("/repos/hothsys/example/pulls/2", calls)
                summary = self.render(out)
                self.assertIn("Input comment count differed from search; thread deferred", summary)
                self.assertIn("checkpoint not advanced", summary)
                self.assertNotIn("#issuecomment-81", summary)
                self.assertNotIn("Reply posted after search", summary)
                self.assertIsNone(functions["build_digest"](out, None, 200))

    def test_discussion_pulls_do_not_spend_review_budget(self):
        items = [candidate(n, ASK, pr=True) for n in range(1, 8)]
        out, calls = self.run_sweep(inputs=items)
        self.assertEqual(out["state"], "complete")
        self.assertEqual([row["number"] for row in out["items"]], list(range(1, 8)))
        self.assertFalse(any("/pulls/" in path for path in calls))

    def test_comment_review_ask_reads_discussion_before_current_head(self):
        ask = ASK.replace("Confirm the fix", "Review the fix")
        responses = {
            "/repos/hothsys/example/issues/1/comments": [comment(1, 90, "VetchTheSpy", ask)],
            "/repos/hothsys/example/pulls/1": pull(1),
            "/repos/hothsys/example/pulls/1/reviews": [],
        }
        out, calls = self.run_sweep(inputs=[candidate(1, comments=1, pr=True)], responses=responses)
        self.assertEqual(out["items"][0]["anchor"], 90)
        self.assertEqual(list(calls)[-3:], list(responses))

    def test_review_cap_does_not_hide_verified_discussion(self):
        pulls = [candidate(n, pr=True) for n in range(2, 8)]
        responses = {}
        for n in range(2, 7):
            responses[f"/repos/hothsys/example/pulls/{n}"] = pull(n)
            responses[f"/repos/hothsys/example/pulls/{n}/reviews"] = []
        out, calls = self.run_sweep(inputs=[candidate(1, ASK)], reviews=pulls, responses=responses)
        self.assertEqual(out["state"], "partial")
        self.assertEqual([row["number"] for row in out["items"]], list(range(1, 7)))
        self.assertNotIn("/repos/hothsys/example/pulls/7", calls)
        self.assertIn("checkpoint not advanced", self.render(out))
        self.assertIn("https://github.com/hothsys/example/issues/1", self.render(out))
        self.assertIsNone(functions["build_digest"](out, None, 200))

    def test_discussion_survives_unavailable_exact_head_on_same_pull(self):
        both = candidate(1, comments=1, pr=True)
        later = candidate(2, comments=1)
        responses = {
            "/repos/hothsys/example/issues/1/comments": [comment(1, 90, "VetchTheSpy", ASK)],
            "/repos/hothsys/example/issues/2/comments": [comment(2, 91, "VetchTheSpy", ASK)],
        }
        out, calls = self.run_sweep(inputs=[both, later], reviews=[both], responses=responses)
        self.assertEqual(out["state"], "partial")
        self.assertEqual([row["signals"] for row in out["items"]], [["input"], ["input"]])
        self.assertEqual(list(calls)[-3:], [*responses, "/repos/hothsys/example/pulls/1"])
        self.assertIsNone(functions["build_digest"](out, None, 200))

    def test_core_budget_preserves_earlier_verified_requests(self):
        items = [candidate(1, comments=1), candidate(2, comments=1)]
        out, calls = self.run_sweep(inputs=items, remaining=1, responses={
            "/repos/hothsys/example/issues/1/comments": [comment(1, 91, "VetchTheSpy", ASK)],
        })
        self.assertEqual(out["state"], "partial")
        self.assertEqual([row["number"] for row in out["items"]], [1])
        self.assertNotIn("/repos/hothsys/example/issues/2/comments", calls)
        self.assertIn("#issuecomment-91", self.render(out))
        self.assertNotIn("Activity sweep complete", self.render(out))

    def test_digest_cutover_partial_and_later_delivery(self):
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


if __name__ == "__main__":
    unittest.main()
