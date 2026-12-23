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
        self.assertIn("loop_abort", self.run_events([wait] * 40))   # a job that never ends

    def test_zero_turns_it_off(self):
        self.assertNotIn("loop_abort", self.run_events([call("a")] * 30, limit="0"))

    def test_bad_value_falls_back_to_default(self):
        with mock.patch.dict(os.environ, {"ORCH_LOOP_ABORT": "mange"}):
            self.assertEqual(orchestrator.loop_abort_after(), 8)


if __name__ == "__main__":
    unittest.main()
