"""Regression test: the priority writer must map the lowercase triage
vocabulary (high/normal/low) onto the board's own option names
(Urgent/High/Medium/Low), with normal aliasing to Medium. Before this fix
every write silently skipped: the exact-name lookup never matched."""
import importlib.util
import os
import unittest
from unittest import mock

spec = importlib.util.spec_from_file_location(
    "chief_priority", os.path.join(os.path.dirname(__file__), "..", ".github", "scripts", "chief-priority.py")
)
prio = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prio)

# A fake board whose option names match the live Operations board.
OPTS = {o.lower(): (o, "id-" + o.lower()) for o in ["Urgent", "High", "Medium", "Low"]}


class Resolve(unittest.TestCase):
    def test_exact_case_insensitive(self):
        self.assertEqual(prio.resolve_option(OPTS, "high"), ("High", "id-high"))
        self.assertEqual(prio.resolve_option(OPTS, "LOW"), ("Low", "id-low"))

    def test_normal_aliases_medium(self):
        self.assertEqual(prio.resolve_option(OPTS, "normal"), ("Medium", "id-medium"))

    def test_unknown_value(self):
        self.assertIsNone(prio.resolve_option(OPTS, "bogus"))


class SetIfEmpty(unittest.TestCase):
    def setUp(self):
        self.sets = []
        patcher = mock.patch.object(prio, "gql", side_effect=lambda q, **v: self.sets.append(v) or {"updateProjectV2ItemFieldValue": {"projectV2Item": {"id": "x"}}})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.cards = {"content-1": ("item-1", None)}

    def test_lowercase_high_writes_high(self):
        ok = prio.set_if_empty("p", "f", OPTS, self.cards, "content-1", "r#1", "high", False)
        self.assertTrue(ok)
        self.assertEqual(self.sets[0]["o"], "id-high")

    def test_normal_writes_medium(self):
        ok = prio.set_if_empty("p", "f", OPTS, self.cards, "content-1", "r#1", "normal", False)
        self.assertTrue(ok)
        self.assertEqual(self.sets[0]["o"], "id-medium")

    def test_low_writes_low(self):
        ok = prio.set_if_empty("p", "f", OPTS, self.cards, "content-1", "r#1", "low", False)
        self.assertTrue(ok)
        self.assertEqual(self.sets[0]["o"], "id-low")

    def test_boss_value_wins(self):
        cards = {"content-1": ("item-1", "Urgent")}
        ok = prio.set_if_empty("p", "f", OPTS, cards, "content-1", "r#1", "low", False)
        self.assertFalse(ok)
        self.assertEqual(self.sets, [])

    def test_unknown_value_skipped(self):
        ok = prio.set_if_empty("p", "f", OPTS, self.cards, "content-1", "r#1", "bogus", False)
        self.assertFalse(ok)
        self.assertEqual(self.sets, [])


if __name__ == "__main__":
    unittest.main()
