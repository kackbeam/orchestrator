import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import webview


class Done(BaseException):
    pass


class QueueClockTest(unittest.TestCase):
    """The time cap is per task and must not count time spent waiting for the graphics card."""

    def run_loop(self, phase, minutes=40):
        clock, stops = [time.time()], []

        def sleep(_):
            clock[0] += 60
            if clock[0] > start + minutes * 60:
                raise Done

        start = clock[0]
        with tempfile.TemporaryDirectory() as d:
            b = Path(d)
            (b / "status.json").write_text(json.dumps(
                {"running": True, "pid": 1, "i": 1, "case": "W4", "phase": phase}), encoding="utf-8")
            (b / "queue.json").write_text(json.dumps({"items": [], "cap": 1800, "started": start}), encoding="utf-8")
            with mock.patch.multiple(webview, BENCH_DIR=b, BENCH_QUEUE=b / "queue.json",
                                     pid_alive=lambda pid: True, bench_stop=stops.append), \
                    mock.patch.object(webview.time, "sleep", sleep), \
                    mock.patch.object(webview.time, "time", lambda: clock[0]):
                with self.assertRaises(Done):
                    webview.bench_queue_loop()
        return stops

    def test_waiting_for_the_graphics_card_is_not_counted(self):
        self.assertEqual(self.run_loop("venter på at re-x holder pause (grafikkortet er optaget)"), [])

    def test_a_slow_model_is_still_stopped(self):
        self.assertEqual(len(self.run_loop("workeren arbejder (forsøg 1) …")), 1)

    def test_bench_writes_the_phase_the_page_looks_for(self):
        src = Path(webview.__file__).with_name("bench.py").read_text(encoding="utf-8")
        self.assertIn('phase=f"venter på at {name} holder pause', src)


if __name__ == "__main__":
    unittest.main()
