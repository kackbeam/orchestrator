"""The worker is stopped after N identical tool calls in a row (ORCH_LOOP_ABORT)."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import orchestrator  # noqa: E402


def call(cmd):
    return json.dumps({"type": "tool_call", "tool": "pwsh", "input": {"command": cmd}}) + "\n"


class LoopAbortTest(unittest.TestCase):
    def run_events(self, lines, limit="8"):
        final = {}
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.dict(os.environ, {"ORCH_LOOP_ABORT": limit}), \
                mock.patch.object(orchestrator, "say"), \
                mock.patch.object(orchestrator, "notify"):
            orchestrator.follow_events(iter(lines), os.path.join(d, "ev.jsonl"), final)
        return final

    def test_stops_after_limit(self):
        final = self.run_events([call("Find-String x")] * 8)
        self.assertIn("loop_abort", final)
        text, rep = final["loop_abort"]
        self.assertEqual(rep, 8)
        self.assertIn("Find-String x", text)

    def test_below_limit_only_warns(self):
        final = self.run_events([call("Find-String x")] * 7)
        self.assertNotIn("loop_abort", final)
        self.assertTrue(final.get("loop_pushed"))   # the 3-in-a-row warning still fires

    def test_different_call_resets_count(self):
        lines = [call("a")] * 5 + [call("b")] + [call("a")] * 5
        self.assertNotIn("loop_abort", self.run_events(lines))

    def test_waiting_for_a_job_is_not_a_loop(self):
        wait = json.dumps({"type": "tool_call", "tool": "job_output", "input": {"job_id": "x", "wait": True}}) + "\n"
        final = self.run_events([wait] * 39)
        self.assertNotIn("loop_abort", final)
        self.assertNotIn("loop_pushed", final)          # and the user gets no push about it
        self.assertNotIn("loop_abort", self.run_events([wait] * 60))   # many polls close together: still waiting
        with mock.patch.object(orchestrator, "WAIT_STUCK_S", 0):   # the same wait for too long: the job never ends
            self.assertIn("loop_abort", self.run_events([wait] * 40))

    def test_two_calls_taking_turns(self):
        self.assertNotIn("loop_abort", self.run_events([call("a"), call("b")] * 7 + [call("a")]))
        final = self.run_events([call("a"), call("b")] * 8)
        text, rep = final["loop_abort"]
        self.assertEqual((rep, final["loop_pair"]), (8, True))
        self.assertIn("a", text)
        self.assertIn(" og ", text)

    def test_two_rounds_are_ordinary_work(self):
        final = self.run_events([call("a"), call("b"), call("a"), call("b"), call("c"), call("a"), call("b")])
        self.assertNotIn("loop_pushed", final)

    def test_three_rounds_warn_once(self):
        final = {}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(orchestrator, "say"), mock.patch.object(orchestrator, "notify"), \
                mock.patch.object(orchestrator, "loop_help", return_value=False) as helper:
            orchestrator.follow_events(iter([call("a"), call("b")] * 3 + [call("a")]), os.path.join(d, "ev.jsonl"), final)
        helper.assert_called_once()
        self.assertIn("to kald", helper.call_args[0][1])

    def test_three_or_four_calls_in_a_ring(self):
        for ring in ("abc", "abcd", "aab"):
            self.assertNotIn("loop_abort", self.run_events([call(c) for c in ring * 8][:-1]), ring)
            final = self.run_events([call(c) for c in ring * 8])
            text, rep = final["loop_abort"]
            self.assertEqual((rep, final["loop_ring"]), (8, len(ring)))
            self.assertEqual(text.count("pwsh"), len(ring))

    def test_a_ring_warns_once_after_three_rounds(self):
        with mock.patch.object(orchestrator, "loop_help", return_value=False) as helper:
            self.run_events([call(c) for c in "xy" + "abc" * 3][:-1])
            helper.assert_not_called()
            self.run_events([call(c) for c in "xy" + "abc" * 4])
        helper.assert_called_once()
        self.assertIn("tre kald", helper.call_args[0][1])

    def test_the_same_checks_after_each_edit_are_not_a_ring(self):
        lines = [x for i in range(20) for x in (call(f"edit {i}"), call("test"), call("read log"))]
        self.assertNotIn("loop_pushed", self.run_events(lines))

    def test_edits_between_the_runs_are_not_a_loop(self):
        lines = [x for i in range(20) for x in (call(f"edit {i}"), call("test"))]
        final = self.run_events(lines)
        self.assertNotIn("loop_pushed", final)

    def test_checking_on_a_job_between_waits_is_not_a_loop(self):
        wait = json.dumps({"type": "tool_call", "tool": "job_output", "input": {"job_id": "x"}}) + "\n"
        final = self.run_events([wait, call("status")] * 20)
        self.assertNotIn("loop_pushed", final)

    def test_zero_turns_it_off(self):
        self.assertNotIn("loop_abort", self.run_events([call("a")] * 30, limit="0"))

    def test_bad_value_falls_back_to_default(self):
        with mock.patch.dict(os.environ, {"ORCH_LOOP_ABORT": "mange"}):
            self.assertEqual(orchestrator.loop_abort_after(), 8)


if __name__ == "__main__":
    unittest.main()
