import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / ".github/scripts"))
from board_sweep_state import HOURS_48, NEW_LIMIT, OVERDUE_LIMIT, Ask, plan


class StateTest(unittest.TestCase):
    def start(self, active=(), uncertain=()):
        return plan(None, active, uncertain, complete=True, now=100, allow_bootstrap=True)[2]

    def test_cutover_omits_old_items_but_tracks_new_event_on_same_thread(self):
        original = [Ask("issue-1/comment-1", 50)]
        state = self.start(original)
        self.assertEqual(plan(state, original, [], complete=True, now=101 + HOURS_48)[:2], ([], []))
        self.assertEqual(
            plan(state, [Ask("issue-1/comment-2", 101)], [], complete=True, now=102)[0],
            ["issue-1/comment-2"],
        )

    def test_failed_and_partial_runs_leave_checkpoint_unchanged(self):
        prior = self.start()
        signal = [Ask("request", 120)]
        self.assertEqual(plan(prior, signal, [], complete=False, now=200), ([], [], None))
        replay = plan(prior, signal, [], complete=True, now=300)
        self.assertEqual(replay[0], ["request"])
        self.assertEqual(prior["items"], {})

    def test_new_overflow_delivers_on_next_run_and_reminders_are_bounded(self):
        asks = [Ask(f"ask-{n:02}", 120 + n, n == 14) for n in range(15)]
        new, _, state = plan(self.start(), asks, [], complete=True, now=200)
        self.assertEqual(len(new), NEW_LIMIT)
        self.assertEqual(new[0], "ask-14")
        additional, _, state = plan(state, asks, [], complete=True, now=300)
        self.assertEqual(set(new + additional), {a.key for a in asks})
        self.assertFalse(set(new) & set(additional))
        _, tail, next_state = plan(state, asks, [], complete=True, now=400 + HOURS_48)
        self.assertEqual(len(tail), OVERDUE_LIMIT)
        self.assertFalse(
            set(tail) & set(plan(next_state, asks, [], complete=True, now=401 + HOURS_48)[1])
        )

    def test_uncertain_keeps_state_and_resolution_drops_entry(self):
        a = Ask("ask", 101)
        _, _, state = plan(self.start(), [a], [], complete=True, now=110)
        _, _, uncertain = plan(state, [], ["ask"], complete=True, now=120)
        self.assertEqual(uncertain["items"], state["items"])
        self.assertEqual(plan(uncertain, [a], [], complete=True, now=130)[0], [])
        self.assertEqual(plan(uncertain, [], [], complete=True, now=130)[2]["items"], {})

    def test_missing_corrupt_or_nonmonotonic_checkpoint_is_a_blocker(self):
        with self.assertRaises(ValueError):
            plan(None, [], [], complete=True, now=120)
        for invalid in ({"version": 200, "complete_at": 100, "items": {}}, self.start()):
            with self.assertRaises(ValueError):
                plan(invalid, [], [], complete=True, now=100)


if __name__ == "__main__":
    unittest.main()
