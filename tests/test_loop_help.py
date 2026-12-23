"""The guard's tip to a worker that repeats itself: fixed tip at once, then the review's tip."""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import orchestrator as o  # noqa: E402

TASK = {"id": "M1.T1", "title": "t", "prompt": "p", "done_when": "d", "test": "python t.py", "base": "abc"}
REVIEW = {"summary": "Kommandoen findes ikke.", "findings": [{"file": "a.py", "problem": "p", "fix": "Brug Select-String."}]}


def call(cmd, tool="pwsh"):
    return json.dumps({"type": "tool_call", "tool": tool, "input": {"command": cmd}}) + "\n"


class LoopHelpTest(unittest.TestCase):
    def setUp(self):
        self.reviewer = mock.Mock()
        self.reviewer.review.return_value = REVIEW
        self.final = {}
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = Path(d.name) / "ev.jsonl"
        for name, val in (("say", mock.Mock()), ("notify", mock.Mock()), ("work_diff", lambda *a: "diff"),
                          ("REVIEWER", self.reviewer), ("LIVE", object()), ("LOOP_STATE", object()),
                          ("LOOP_FINAL", self.final), ("CURRENT_TASK", dict(TASK)), ("tips_for", lambda i: [])):
            p = mock.patch.object(o, name, val)
            p.start()
            self.addCleanup(p.stop)

    def run_events(self, lines):
        o.follow_events(iter(lines), self.path, self.final)

    def wait_review(self):
        end = time.time() + 5
        while self.final.get("loop_pending") and time.time() < end:
            time.sleep(0.01)

    def test_tip_reaches_the_next_model_call(self):
        self.assertIsNone(o.live_tip())
        self.run_events([call("x")] * 3)
        self.wait_review()
        self.assertIn("Brug Select-String.", o.live_tip())
        self.assertIn("Vagten sender", o.notify.call_args[0][0])

    def test_fixed_tip_without_reviewer(self):
        with mock.patch.object(o, "REVIEWER", None):
            self.run_events([call("x")] * 3)
        self.assertIn("Du går i ring", o.live_tip())

    def test_tip_goes_away_when_the_worker_moves_on(self):
        self.run_events([call("x")] * 3)
        self.wait_review()
        self.run_events([call("a"), call("b"), call("c")])
        self.assertIsNone(o.live_tip())

    def test_model_test_and_waiting_get_no_help(self):
        self.run_events([call("job", "job_output")] * 3)
        self.assertIsNone(o.live_tip())
        o.CURRENT_TASK.pop("base")
        self.run_events([call("x")] * 3)
        self.assertIsNone(o.live_tip())
        self.reviewer.review.assert_not_called()

    def test_at_most_two_reviews_per_attempt(self):
        for c in "abcd":
            self.run_events([call(c)] * 3)
            self.wait_review()
        self.assertEqual(self.reviewer.review.call_count, 2)

    def test_review_failure_does_not_break_the_run(self):
        self.reviewer.review.side_effect = RuntimeError("nede")
        self.run_events([call("x")] * 3)
        self.wait_review()
        self.assertFalse(self.final["loop_pending"])
        self.assertIn("Du går i ring", o.live_tip())

    def test_abort_waits_for_the_tip(self):
        self.assertTrue(o.loop_should_abort({"_rep": 8}, 8))
        self.assertFalse(o.loop_should_abort({"_rep": 8, "loop_pending": True}, 8))
        self.assertFalse(o.loop_should_abort({"_rep": 9, "tip_rep": 7}, 8))
        self.assertTrue(o.loop_should_abort({"_rep": 10, "tip_rep": 7}, 8))
        self.assertTrue(o.loop_should_abort({"_rep": 16, "loop_pending": True}, 8))
        self.assertFalse(o.loop_should_abort({"_rep": 30}, 0))

    def test_a_wait_is_only_stuck_after_a_long_time_not_after_many_polls(self):
        final = {}
        for _ in range(45):
            o.loop_count(final, "job_output", "j1", "job_output j1")
        self.assertFalse(o.wait_stuck(final))
        final["_row_t0"] -= o.WAIT_STUCK_S
        self.assertTrue(o.wait_stuck(final))

    def test_a_looping_answer_is_cut_off_when_the_tip_is_ready(self):
        live = mock.Mock()
        ready = []
        live.restart.side_effect = lambda n: ready.append((n, o.live_tip()))
        with mock.patch.object(o, "LIVE", live):
            self.path.write_text("", encoding="utf-8")
            self.assertTrue(o.loop_help(self.final, "du skriver det samme", self.path, 7))
            end = time.time() + 5
            while not ready and time.time() < end:
                time.sleep(0.01)
        self.assertEqual(ready[0][0], 7)
        self.assertIn("Brug Select-String.", ready[0][1])

    def test_a_repeated_tool_call_cuts_nothing_off(self):
        live = mock.Mock()
        with mock.patch.object(o, "LIVE", live):
            self.run_events([call("x")] * 3)
            self.wait_review()
        live.restart.assert_not_called()

    def test_the_next_attempt_is_told(self):
        self.assertEqual(o.loop_note(self.final), "")
        self.run_events([call("x")] * 3)
        self.wait_review()
        self.assertIn("3 gange i træk", o.loop_note(self.final))
        self.assertIn("Brug Select-String.", o.loop_note(self.final))


if __name__ == "__main__":
    unittest.main()
