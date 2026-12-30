import json
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bench
import bench_cases
import orchestrator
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

    def test_the_other_tasks_still_run_after_a_timeout(self):
        cur = {"type": "worker", "kind": "local", "model": "m", "cases": "both"}
        other = {**cur, "model": "n"}
        q = {"items": [other], "current": cur}
        webview.queue_rest(q, 5)                 # stopped on W5, the fifth of six
        self.assertEqual(q["items"], [{**cur, "cases": "W6"}, other])
        for done, now in ((6, cur), (0, cur), (3, None)):   # the last task, not begun, not started from the queue
            q = {"items": [other], "current": now}
            webview.queue_rest(q, done)
            self.assertEqual(q["items"], [other])

    def test_a_timeout_starts_the_next_task_with_a_new_clock(self):
        clock, stops, starts = [time.time()], [], []
        start = clock[0]
        cur = {"type": "worker", "kind": "local", "model": "m", "cases": "full"}
        with tempfile.TemporaryDirectory() as d:
            b = Path(d)

            def status(running, pid, i, case):
                (b / "status.json").write_text(json.dumps({"running": running, "pid": pid, "i": i, "case": case, "phase": "x"}), encoding="utf-8")

            def sleep(_):
                clock[0] += 60
                if clock[0] > start + 100 * 60:
                    raise Done

            def stop(reason):
                stops.append((clock[0] - start) // 60)
                status(False, 1, 1, "W4")

            def begin(item):
                starts.append(item["cases"])
                status(True, 2, 1, item["cases"])
                return 200, ""

            status(True, 1, 1, "W4")
            (b / "queue.json").write_text(json.dumps({"items": [], "cap": 3600, "started": start, "current": cur}), encoding="utf-8")
            with mock.patch.multiple(webview, BENCH_DIR=b, BENCH_QUEUE=b / "queue.json", pid_alive=lambda pid: True,
                                     bench_stop=stop, bench_start=begin), \
                    mock.patch.object(webview.time, "sleep", sleep), mock.patch.object(webview.time, "time", lambda: clock[0]):
                with self.assertRaises(Done):
                    webview.bench_queue_loop()
                left = webview.queue_read()["items"]
        self.assertEqual(len(stops), 1)          # W5 has not used its own hour yet
        self.assertEqual((starts, [x["cases"] for x in left]), (["W5"], ["W6"]))

    def test_the_cap_is_an_hour_at_most(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.multiple(webview, BENCH_DIR=Path(d), BENCH_QUEUE=Path(d) / "queue.json"):
            for sent, used in ((3600, 3600), (None, 3600), (99999, 3600), (300, 300)):
                webview.queue_add({"type": "worker", "cases": "easy", "cap": sent, "items": [{"kind": "local", "model": "m"}]})
                self.assertEqual(webview.queue_read()["cap"], used)

    def test_bench_writes_the_phase_the_page_looks_for(self):
        src = Path(webview.__file__).with_name("bench.py").read_text(encoding="utf-8")
        self.assertIn('phase=f"venter på at {name} holder pause', src)


class BothSetsTest(unittest.TestCase):
    """A worker can be tested on the easy and the hard set in one go."""

    def ids(self, typ, cases):
        return [c["id"] for c in bench_cases.pick(typ, cases)]

    def test_which_tasks_run(self):
        self.assertEqual([self.ids("worker", c) for c in ("quick", "full", "easy", "both")],
                         [["W4"], ["W4", "W5", "W6"], ["W1", "W2", "W3"], ["W1", "W2", "W3", "W4", "W5", "W6"]])
        self.assertEqual([self.ids("planner", c) for c in ("quick", "full")], [["P1"], ["P1", "P2", "P3"]])

    def test_the_planner_has_one_set(self):
        self.assertEqual([webview.bench_cases_of("planner", c) for c in ("quick", "full", "easy", "both", None)], ["quick", "full", "full", "full", "quick"])
        self.assertEqual([webview.bench_cases_of("worker", c) for c in ("quick", "full", "easy", "both", "x")], ["quick", "full", "easy", "both", "quick"])

    def queue(self, *adds):
        with tempfile.TemporaryDirectory() as d, mock.patch.multiple(webview, BENCH_DIR=Path(d), BENCH_QUEUE=Path(d) / "queue.json"):
            for model, cases in adds:
                self.assertEqual(webview.queue_add({"type": "worker", "cases": cases, "items": [{"kind": "local", "model": model}]})[0], 200)
            return [(x["model"], x["cases"]) for x in webview.queue_read()["items"]]

    def test_both_takes_over_the_place_of_the_same_model(self):
        self.assertEqual(self.queue(("a", "full"), ("b", "full"), ("a", "easy"), ("a", "both")), [("a", "both"), ("b", "full")])

    def test_nothing_is_tested_twice(self):
        self.assertEqual(self.queue(("a", "both"), ("a", "full"), ("a", "easy"), ("a", "both")), [("a", "both")])
        self.assertEqual(self.queue(("a", "full"), ("a", "easy"), ("a", "full")), [("a", "full"), ("a", "easy")])

    def test_one_task_by_its_id(self):
        self.assertEqual([self.ids("worker", c) for c in ("W2", "W5")] + [self.ids("planner", "P3")], [["W2"], ["W5"], ["P3"]])
        self.assertEqual([webview.bench_cases_of("worker", c) for c in ("W2", "P1", "W9", "--x")], ["W2", "quick", "quick", "quick"])
        self.assertEqual([webview.bench_cases_of("planner", c) for c in ("P2", "W2")], ["P2", "quick"])

    def test_one_task_in_the_queue(self):
        self.assertEqual(self.queue(("a", "W2"), ("b", "W2"), ("a", "W2"), ("a", "W3")), [("a", "W2"), ("b", "W2"), ("a", "W3")])
        self.assertEqual(self.queue(("a", "easy"), ("a", "W2"), ("a", "W5")), [("a", "easy"), ("a", "W5")])
        self.assertEqual(self.queue(("a", "W2"), ("b", "W4"), ("a", "W3"), ("a", "easy")), [("a", "easy"), ("b", "W4")])

    @unittest.skipUnless(shutil.which("node"), "node mangler")
    def test_the_page_knows_the_same_tasks(self):
        src = Path(webview.__file__).read_text(encoding="utf-8")
        part = src[src.index("function benchIds("):]
        asked = [(t, c) for t, cs in (("worker", ("quick", "full", "easy", "both", "W1", "W6")), ("planner", ("quick", "full", "P2"))) for c in cs]
        js = part[:part.index("\n}\n") + 3] + f"console.log(JSON.stringify({json.dumps(asked)}.map(([t, c]) => benchIds(t, c))));"
        r = subprocess.run(["node", "-"], input=js, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(json.loads(r.stdout or "null"), [self.ids(t, c) for t, c in asked], r.stderr)

    def test_an_easy_task_is_run_and_gets_its_own_points(self):
        """The whole way through bench.py with a worker that writes the right answer: no model is asked."""
        answer = ("import sys\nT = [(1000, 'M'), (900, 'CM'), (500, 'D'), (400, 'CD'), (100, 'C'), (90, 'XC'), (50, 'L'), (40, 'XL'), (10, 'X'),"
                  " (9, 'IX'), (5, 'V'), (4, 'IV'), (1, 'I')]\n"
                  "def to_roman(n):\n    if type(n) is not int or not 0 < n < 4000:\n        raise ValueError(n)\n    s = ''\n"
                  "    for v, r in T:\n        s += r * (n // v)\n        n %= v\n    return s\n"
                  "ALL = {to_roman(i): i for i in range(1, 4000)}\n"
                  "def from_roman(s):\n    if not isinstance(s, str) or s.upper() not in ALL:\n        raise ValueError(s)\n    return ALL[s.upper()]\n"
                  "if __name__ == '__main__':\n    try:\n        a = sys.argv[1]\n        print(to_roman(int(a)) if a.isdigit() else from_roman(a))\n"
                  "    except (ValueError, IndexError):\n        print('ugyldigt', file=sys.stderr)\n        sys.exit(1)\n")

        def worker(st, task, note):
            for folder in (st.logs, Path(st.proj) / "tools"):
                folder.mkdir(parents=True, exist_ok=True)
            (Path(st.proj) / "tools" / "roman.py").write_text(answer, encoding="utf-8")
            return "RESULT: ok"
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d, mock.patch.multiple(
                bench, BENCH=Path(d), RESULTS=Path(d) / "results.jsonl", STATUS=Path(d) / "status.json", o=orchestrator, create=True,
                wait_for_gpu=lambda: None, start_model=lambda m: 0, say=lambda *a: None), \
                mock.patch.multiple(orchestrator, run_worker=worker, start_live=lambda st: None, LIVE=None, CURRENT_TASK=None, say=lambda *a, **k: None):
            bench.run_worker_bench(SimpleNamespace(kind="local", model="m"), bench_cases.pick("worker", "both")[:1], "r")
            got = json.loads((Path(d) / "results.jsonl").read_text(encoding="utf-8"))
        self.assertEqual((got["case"], got["score"], got["passed"]), ("W1", 100, 1), got)
        self.assertNotIn("suite", got)          # so the page puts it in the easy table


if __name__ == "__main__":
    unittest.main()
