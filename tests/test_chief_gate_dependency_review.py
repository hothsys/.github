"""Dependabot review requests use live PR evidence and do not change merge decisions."""

import importlib.util
import pathlib
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("gate", ROOT / ".github/scripts/chief/gate.py")
gate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gate)

REPO = "hothsys/delta"
PR = f"repos/{REPO}/pulls/149"
TIMELINE = f"repos/{REPO}/issues/149/timeline?per_page=100"
HEAD = "f" * 40
BASE = "b" * 40
CFG = {"bot": "admiral-worlock[bot]", "approvers": {"mindfazer", "VetchTheSpy"}}


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.pr = {
            "number": 149,
            "state": "open",
            "draft": False,
            "user": {"login": "dependabot[bot]"},
            "labels": [],
            "head": {"sha": HEAD, "repo": {"full_name": REPO}},
            "base": {"sha": BASE},
            "requested_reviewers": [],
            "requested_teams": [],
        }
        self.decision = {
            "number": 149,
            "author": "dependabot[bot]",
            "head": HEAD,
            "base": BASE,
            "risk": "medium",
            "labels": [],
            "held": False,
            "approved_by": [],
            "ci": "failing",
            "action": "wait",
        }
        self.reviews, self.timeline, self.posts = [], [], []
        self.api = patch.object(gate, "api", side_effect=self.github).start()
        self.addCleanup(patch.stopall)

    def github(self, path, *, paginate=False, method=None, fields=None):
        if path == PR:
            return self.pr
        if path == PR + "/reviews?per_page=100" and paginate:
            return self.reviews
        if path == TIMELINE and paginate:
            return self.timeline
        if path == PR + "/requested_reviewers" and method == "POST":
            login = fields["reviewers[]"]
            self.posts.append(login)
            self.pr["requested_reviewers"].append({"login": login})
            return self.pr
        raise AssertionError((path, paginate, method, fields))

    def route(self, stage="4"):
        return gate.route_dependency_review(REPO, self.decision, stage, CFG)

    def review(self, login, state="COMMENTED", head=HEAD):
        return {"user": {"login": login}, "commit_id": head, "state": state}

    def test_red_medium_and_repeat_run(self):
        self.route()
        self.route()
        self.assertEqual(self.posts, ["mindfazer"])
        self.assertEqual(self.decision["action"], "wait")

    def test_low_routes_once_to_mindfazer(self):
        self.decision["risk"] = "low"
        self.route()
        self.route()
        self.assertEqual(self.posts, ["mindfazer"])

    def test_low_waits_for_trusted_peer_on_the_current_head(self):
        self.pr.update(
            {
                "mergeable_state": "clean",
                "_stage4_proven": True,
                "_verified_dependency_head": HEAD,
                "_patches": [
                    {
                        "filename": "requirements.txt",
                        "patch": "-fastapi>=0.168.1\n+fastapi>=0.168.3",
                    }
                ],
                "additions": 1,
                "deletions": 1,
            }
        )
        green = [{"name": "Tests", "conclusion": "success", "status": "completed"}]
        red = [{**green[0], "conclusion": "failure"}]
        peer = self.review("mindfazer", "APPROVED")
        for stage in ("2", "3", "4"):
            for reviews, checks, expected in (
                ([], green, "wait"),
                ([self.review("mindfazer", "APPROVED", "e" * 40)], green, "wait"),
                ([self.review("mindfazer")], green, "wait"),
                ([self.review(CFG["bot"], "APPROVED")], green, "wait"),
                ([peer], red, "wait"),
                ([peer], green, "merge"),
            ):
                with self.subTest(stage=stage, reviews=reviews, checks=checks):
                    verdict = gate.decide(
                        self.pr,
                        ["requirements.txt"],
                        reviews,
                        0,
                        checks,
                        [],
                        [],
                        {**CFG, "stage": stage},
                    )
                    self.assertEqual(
                        (verdict["risk"], verdict["bump"], verdict["action"]),
                        ("low", "patch", expected),
                    )
                    self.assertFalse(verdict["dependency_exception"])
                    self.assertNotIn("no peer approval needed", gate.report_body(verdict, stage))

    def test_high(self):
        self.decision["risk"] = "high"
        self.route()
        self.assertEqual(self.posts, ["VetchTheSpy"])

    def test_does_not_replace_existing_users_or_teams(self):
        self.pr["requested_reviewers"] = [{"login": "existing"}]
        self.route()
        self.pr["requested_reviewers"] = []
        self.pr["requested_teams"] = [{"slug": "maintainers"}]
        self.route()
        self.assertEqual(self.posts, [])

    def test_completed_comment_satisfies_request_for_current_head_only(self):
        self.reviews.append(self.review("MINDFazer"))
        self.route()
        self.assertEqual(self.posts, [])
        self.pr["head"]["sha"] = self.decision["head"] = "e" * 40
        self.route()
        self.assertEqual(self.posts, ["mindfazer"])

    def test_dismissed_review_not_re_requested(self):
        self.reviews.append(self.review("mindfazer", "DISMISSED"))
        self.route()
        self.assertEqual(self.posts, [])

    def test_another_trusted_approval_racing_gate_counts(self):
        self.reviews.append(self.review("VetchTheSpy", "APPROVED"))
        self.route()
        self.assertEqual(self.posts, [])

    def test_pending_review_does_not_count(self):
        self.reviews.append(self.review("mindfazer", "PENDING"))
        self.route()
        self.assertEqual(self.posts, ["mindfazer"])

    def test_review_request_removal_honored(self):
        self.timeline.extend(
            [
                {"event": "review_requested", "requested_reviewer": {"login": "mindfazer"}},
                {"event": "review_request_removed", "requested_reviewer": {"login": "mindfazer"}},
            ]
        )
        self.route()
        self.assertEqual(self.posts, [])

    def test_stale_or_ineligible_pr_is_not_written(self):
        for key, value in (
            ("draft", True),
            ("state", "closed"),
            ("head", {"sha": "e" * 40}),
            ("head", {"sha": HEAD, "repo": None}),
            ("base", {"sha": "c" * 40}),
            ("labels", [{"name": "needs-human"}]),
            ("user", {"login": "renovate[bot]"}),
        ):
            with self.subTest(key=key, value=value), patch.dict(self.pr, {key: value}):
                self.route()
        self.assertEqual(self.posts, [])

    def test_no_routing_when_proof_read_unavailable(self):
        original = self.github

        def broken(path, **kw):
            if path == TIMELINE:
                raise RuntimeError("timeline unavailable")
            return original(path, **kw)

        self.api.side_effect = broken
        self.route()
        self.assertEqual(self.posts, [])

    def test_human_request_after_the_first_read_still_wins(self):
        original = self.github

        def with_manual_request(path, **kw):
            if path == TIMELINE:
                self.pr["requested_reviewers"] = [{"login": "manual"}]
            return original(path, **kw)

        self.api.side_effect = with_manual_request
        self.route()
        self.assertEqual(self.posts, [])

    def test_existing_medium_and_high_merge_decisions_stay_human(self):
        self.pr.update({"mergeable_state": "clean", "_stage4_proven": True})
        reviews = [self.review("VetchTheSpy", "APPROVED")]
        green = [{"name": "Tests", "conclusion": "success", "status": "completed"}]
        for files, risk in ((["app.js"], "medium"), ([".github/workflows/ci.yml"], "high")):
            with self.subTest(risk=risk):
                verdict = gate.decide(
                    self.pr, files, reviews, 0, green, [], [], {**CFG, "stage": "4"}
                )
                self.assertEqual((verdict["risk"], verdict["action"]), (risk, "wait_human"))
                gate.route_dependency_review(REPO, verdict, "4", CFG)
        self.api.assert_not_called()

    def test_dry_run_never_requests_review(self):
        self.api.side_effect = lambda *args, **kwargs: []
        with (
            patch.object(gate, "report_body", return_value=""),
            patch.object(gate, "red_notice", return_value=None),
            patch.object(gate, "route_dependency_review") as route,
        ):
            gate.apply(REPO, self.decision, "4", True, CFG)
            route.assert_not_called()

    def test_no_routing_read_for_out_of_scope_decisions(self):
        for change in (
            {"author": "renovate[bot]"},
            {"author": "developer"},
            {"held": True},
            {"approved_by": ["someone"]},
        ):
            with self.subTest(change=change), patch.dict(self.decision, change):
                self.route()
        self.route(stage="3")
        self.api.assert_not_called()


if __name__ == "__main__":
    unittest.main()
