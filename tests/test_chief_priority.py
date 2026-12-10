"""Regression tests: the priority writer maps the lowercase triage vocabulary
(high/normal/low) onto the field's own option names (Urgent/High/Medium/Low),
with normal aliasing to Medium, and never rewrites a value already set (#434:
repointed from the removed board field to the built-in org issue field)."""
import importlib.util
import os
import unittest
from unittest import mock

spec = importlib.util.spec_from_file_location(
    "chief_priority", os.path.join(os.path.dirname(__file__), "..", ".github", "scripts", "chief", "priority.py")
)
prio = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prio)

# A fake field whose option names match the live org issue field.
OPTS = {o.lower(): (o, "id-" + o.lower()) for o in ["Urgent", "High", "Medium", "Low"]}


class Resolve(unittest.TestCase):
    def test_exact_case_insensitive(self):
        self.assertEqual(prio.resolve_option(OPTS, "high"), ("High", "id-high"))
        self.assertEqual(prio.resolve_option(OPTS, "LOW"), ("Low", "id-low"))

    def test_normal_aliases_medium(self):
        self.assertEqual(prio.resolve_option(OPTS, "normal"), ("Medium", "id-medium"))

    def test_unknown_value(self):
        self.assertIsNone(prio.resolve_option(OPTS, "bogus"))


class CurrentPriority(unittest.TestCase):
    def issue(self, value):
        node = {"value": value, "field": {"name": "Priority"}} if value else None
        return {"priority": {"nodes": [node] if node else []}}

    def test_reads_value(self):
        self.assertEqual(prio.current_priority(self.issue("High")), "High")

    def test_empty_when_unset(self):
        self.assertIsNone(prio.current_priority(self.issue(None)))

    def test_empty_when_no_nodes(self):
        self.assertIsNone(prio.current_priority({"priority": None}))


class SetIfEmpty(unittest.TestCase):
    def setUp(self):
        self.sets = []
        patcher = mock.patch.object(
            prio,
            "gql",
            side_effect=lambda q, **v: self.sets.append(v) or {"setIssueFieldValue": {"issue": {"id": "x"}}},
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_lowercase_high_writes_high(self):
        ok = prio.set_if_empty("f", OPTS, None, "issue-1", "r#1", "high", False)
        self.assertTrue(ok)
        self.assertEqual(self.sets[0]["o"], "id-high")

    def test_normal_writes_medium(self):
        ok = prio.set_if_empty("f", OPTS, None, "issue-1", "r#1", "normal", False)
        self.assertTrue(ok)
        self.assertEqual(self.sets[0]["o"], "id-medium")

    def test_low_writes_low(self):
        ok = prio.set_if_empty("f", OPTS, None, "issue-1", "r#1", "low", False)
        self.assertTrue(ok)
        self.assertEqual(self.sets[0]["o"], "id-low")

    def test_boss_value_wins(self):
        ok = prio.set_if_empty("f", OPTS, "Urgent", "issue-1", "r#1", "low", False)
        self.assertFalse(ok)
        self.assertEqual(self.sets, [])

    def test_unknown_value_skipped(self):
        ok = prio.set_if_empty("f", OPTS, None, "issue-1", "r#1", "bogus", False)
        self.assertFalse(ok)
        self.assertEqual(self.sets, [])


class FieldMeta(unittest.TestCase):
    def test_finds_priority_by_name(self):
        data = {
            "organization": {
                "issueFields": {
                    "nodes": [
                        {"name": "Effort", "id": "e", "options": []},
                        {
                            "name": "Priority",
                            "id": "p",
                            "options": [{"name": "High", "id": "h"}, {"name": "Low", "id": "l"}],
                        },
                    ]
                }
            }
        }
        with mock.patch.object(prio, "gql", return_value=data):
            fid, opts = prio.field_meta("org")
        self.assertEqual(fid, "p")
        self.assertEqual(opts["high"], ("High", "h"))


if __name__ == "__main__":
    unittest.main()
