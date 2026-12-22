"""The rule that tests the free NVIDIA models every 8 hours."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import webview  # noqa: E402

NV = list(webview.CLOUD_MODELS["nvidia"])
H = 3600


class SpeedAutoTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        for p in (mock.patch.object(webview, "BENCH_DIR", self.dir),
                  mock.patch.object(webview, "queue_read", lambda: {"items": self.queue})):
            p.start()
            self.addCleanup(p.stop)
        self.queue = []
        p = mock.patch.object(webview, "speed_start", return_value=(200, "ok"))
        self.start = p.start()
        self.addCleanup(p.stop)

    def status(self, name, **d):
        (self.dir / name).write_text(json.dumps(d), encoding="utf-8")

    def test_off_by_default(self):
        self.assertFalse(webview.speed_auto_check(100 * H))
        self.start.assert_not_called()

    def test_runs_every_eight_hours(self):
        webview.speed_auto_set({"on": True})
        self.assertTrue(webview.speed_auto_check(100 * H))
        self.assertEqual(self.start.call_args[0][0]["models"], NV)
        self.assertFalse(webview.speed_auto_check(107.9 * H))
        self.assertTrue(webview.speed_auto_check(108 * H))

    def test_full_test_by_hand_counts_but_a_single_model_does_not(self):
        webview.speed_auto_write(True, 90 * H)
        self.status("speed_status.json", started=95 * H, models=NV[:1])
        self.assertEqual(webview.speed_auto()["next"], 98 * H)
        self.status("speed_status.json", started=95 * H, models=NV)
        self.assertEqual(webview.speed_auto()["next"], 103 * H)

    def test_waits_for_a_model_test_and_for_another_speed_test(self):
        webview.speed_auto_write(True, 0)
        self.queue = [{"model": "x"}]
        self.assertFalse(webview.speed_auto_check(100 * H))
        self.queue = []
        self.start.return_value = (409, "kører")
        self.assertFalse(webview.speed_auto_check(100 * H))
        self.start.return_value = (200, "ok")
        self.assertTrue(webview.speed_auto_check(100 * H))   # still due afterwards

    def test_turning_it_off_keeps_the_last_time(self):
        webview.speed_auto_write(True, 90 * H)
        webview.speed_auto_set({"on": False})
        self.assertEqual((webview.speed_auto()["on"], webview.speed_auto()["last"]), (False, 90 * H))


if __name__ == "__main__":
    unittest.main()
