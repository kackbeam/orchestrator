"""After an answer is cut off at the ceiling, the cloud worker's next attempt thinks one step less."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import orchestrator as o  # noqa: E402
from orch_common import lower_think, think_levels  # noqa: E402

SUPER = think_levels("nvidia", "nvidia/nemotron-3.5-super-vl-120b-a12b")   # off, low, high
ULTRA = think_levels("nvidia", "nvidia/nemotron-3-ultra-550b-a55b")        # off, medium, high


class LowerThinkTest(unittest.TestCase):
    def test_next_level_the_model_has(self):
        self.assertEqual(lower_think(SUPER, "high"), "low")      # Super has no medium
        self.assertEqual(lower_think(ULTRA, "high"), "medium")
        self.assertEqual(lower_think(ULTRA, "high", 2), "medium")   # never down to off

    def test_nothing_lower_than_the_lowest_thinking_level(self):
        self.assertIsNone(lower_think(SUPER, "low"))
        self.assertIsNone(lower_think(SUPER, "off"))
        self.assertIsNone(lower_think({"off": "none", "on": "high"}, "on"))
        self.assertIsNone(lower_think(SUPER, "high", 0))


class CutOffThinkTest(unittest.TestCase):
    def setUp(self):
        proxy = mock.Mock(extra={"reasoning_effort": "high"})
        p = [mock.patch.object(o, "CLOUD_THINK", (SUPER, "high", {"reasoning_effort": "high"})),
             mock.patch.object(o, "LIVE_CLOUD", proxy), mock.patch.object(o, "say"),
             mock.patch.dict(os.environ, {"ORCH_NO_LIVE": ""})]
        for x in p:
            x.start()
            self.addCleanup(x.stop)

    def test_first_attempt_keeps_the_chosen_level(self):
        self.assertEqual(o.cloud_think_fields({"id": "M1.T1"}), {"reasoning_effort": "high"})

    def test_after_a_cut_off_the_level_goes_down(self):
        self.assertEqual(o.cloud_think_fields({"id": "M1.T1", "_cut_offs": 1}), {"reasoning_effort": "low"})
        o.say.assert_called_once()
        self.assertIn("lav", o.say.call_args[0][0])

    def test_a_new_task_starts_at_the_chosen_level_again(self):
        o.cloud_think_fields({"id": "M1.T1", "_cut_offs": 2})
        self.assertEqual(o.cloud_think_fields({"id": "M1.T2"}), {"reasoning_effort": "high"})

    def test_each_cut_off_is_counted_on_the_task(self):
        task, final = {"id": "M1.T1"}, {"reason": {"kind": "max-tokens"}, "last_out": 65536}
        self.assertIn("skåret over", o.note_cut_off(task, final))
        o.note_cut_off(task, final)
        self.assertEqual(task["_cut_offs"], 2)
        self.assertTrue(task["_cut_off"])
        self.assertEqual(o.cloud_think_fields(task), {"reasoning_effort": "low"})   # Super has nothing between low and high
        self.assertEqual(o.note_cut_off(task, {"reason": {"kind": "done"}}), "")
        self.assertNotIn("_cut_off", task)
        self.assertEqual(task["_cut_offs"], 2)   # the count stays for the rest of the task

    def test_without_the_live_proxy_nothing_changes(self):
        with mock.patch.object(o, "LIVE_CLOUD", None):
            self.assertIsNone(o.cut_off_think({"_cut_offs": 1}))


if __name__ == "__main__":
    unittest.main()
