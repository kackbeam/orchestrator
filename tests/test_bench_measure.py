"""The model test's numbers: speed per attempt, stall rule, pool score, old and stopped results."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import bench  # noqa: E402
import liveproxy  # noqa: E402
import orch_common  # noqa: E402
import watch  # noqa: E402
import webview  # noqa: E402


class ProxyTimingTest(unittest.TestCase):
    def setUp(self):
        self.p = liveproxy.LiveProxy("http://127.0.0.1:9")
        self.addCleanup(self.p.close)

    def test_wait_is_counted_once_per_call(self):
        self.p.call_start = time.time() - 5
        self.p._piece("content", "hello")
        self.p._piece("content", "world")
        self.assertEqual(len(self.p.waits), 1)
        self.assertAlmostEqual(self.p.waits[0], 5, delta=1)

    def test_reset_starts_a_new_count(self):
        self.p._piece("content", "x" * 400)
        self.p.reset()
        self.assertEqual((self.p.total_tokens, self.p.waits, self.p.rate_tokens), (0, [], 0))

    def test_activity_survives_the_next_calls_start(self):
        self.p._piece("content", "hello")
        self.p.first_token = self.p.last_token = None   # what _handle does when a call starts
        self.assertAlmostEqual(self.p.last_activity, time.time(), delta=1)


class StallTest(unittest.TestCase):
    def alerts(self, activity, case_age):
        w, got = watch.Watch(), []
        w._alert = lambda kind, detail: got.append(kind)
        w.activity = lambda: activity
        w.set_case("W4")
        w.case_t0 = time.time() - case_age
        with mock.patch.object(watch.time, "sleep", side_effect=[None, StopIteration]):
            with self.assertRaises(StopIteration):
                w._loop()
        return got

    def test_recent_output_in_a_long_case(self):
        self.assertEqual(self.alerts(time.time() - 5, 780), [])

    def test_real_silence_warns(self):
        self.assertEqual(self.alerts(time.time() - 200, 780), ["stille"])

    def test_output_from_the_previous_case_is_ignored(self):
        self.assertEqual(self.alerts(time.time() - 900, 10), [])


class ResultsTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)
        self.results = self.dir / "results.jsonl"

    def write(self, *rows):
        base = {"type": "worker", "kind": "nvidia", "model": "m"}
        self.results.write_text("".join(json.dumps(dict(base, **r)) + "\n" for r in rows), encoding="utf-8")

    def test_pool_score_uses_newest_v2_and_skips_down_and_stopped(self):
        self.write({"case": "W1", "score": 100}, {"case": "W4", "suite": "v2", "score": 20},
                   {"case": "W4", "suite": "v2", "score": 60}, {"case": "W5", "suite": "v2", "score": 0, "stopped": True},
                   {"case": "W6", "suite": "v2", "score": 0, "down": True})
        self.assertEqual(orch_common.bench_score("m", self.results), 60)

    def test_pool_score_falls_back_to_v1(self):
        self.write({"case": "W1", "score": 90})
        self.assertEqual(orch_common.bench_score("m", self.results), 90)

    def test_a_test_with_only_short_answers_gets_a_marked_speed(self):
        self.assertEqual(bench.worker_speed(300, 10, 900, 60), {"tps": 30.0})
        self.assertEqual(bench.worker_speed(0, 0.0, 900, 60), {"tps": 15.0, "tps_old": True})
        self.assertEqual(bench.worker_speed(0, 0.0, 20, 13), {"tps": None})   # it hardly answered

    def test_old_speed_is_hidden_or_marked(self):
        def fixed(**kw):
            e = webview.fix_old_speed(dict({"type": "worker", "kind": "local", "case": "W4", "attempts": 1, "tps": 13}, **kw))
            return e["tps"], bool(e.get("tps_old"))
        self.assertEqual(fixed(), (13, True))
        self.assertEqual(fixed(case="W5"), (None, False))
        self.assertEqual(fixed(tps=-5.2), (None, False))
        self.assertEqual(fixed(case="W5", speed_v=2), (13, False))

    def test_stop_saves_the_running_task_even_under_the_queue_lock(self):
        pending = {"id": "abc123", "type": "worker", "kind": "nvidia", "model": "m", "case": "W4", "t0": time.time() - 60}
        (self.dir / "status.json").write_text(json.dumps({"running": True, "pid": 1, "pending": pending}), encoding="utf-8")
        with mock.patch.object(webview, "BENCH_DIR", self.dir), mock.patch.object(webview, "pid_alive", return_value=True), \
             mock.patch.object(webview.subprocess, "run"), webview._BENCH_LOCK:
            self.assertEqual(webview.bench_stop("tidsgrænse nået")[0], 200)
        row = json.loads(self.results.read_text(encoding="utf-8"))
        self.assertTrue(row["stopped"])
        self.assertEqual((row["stop_reason"], row["case"]), ("tidsgrænse nået", "W4"))
        self.assertAlmostEqual(row["secs"], 60, delta=2)
        self.assertNotIn("pending", json.loads((self.dir / "status.json").read_text(encoding="utf-8")))


if __name__ == "__main__":
    unittest.main()
