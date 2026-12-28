"""The countdown in the page's header: how long the worker's attempt may still take. No server, no model."""
import json, shutil, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import orchestrator as o
import webview

T0 = 1_000_000.0


class Folder(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.orch = Path(d.name)
        (self.orch / "logs").mkdir()


class Page(Folder):
    def left(self, minutes, run=None, **task):
        # as in plan.json while the worker is at work: the attempt is not among the task's `runs` yet
        t = {"id": "M1.T1", "status": "pending", "in_progress": True, "attempts": 1, **task}
        run = {"clock": True, "started": T0 - 60} if run is None else run
        with mock.patch.dict(webview.os.environ, {"ORCH_WORKER_TIMEOUT_MIN": ""}):
            return webview.attempt_left(self.orch, run, [{"id": "M1.T0", "status": "done"}, t], T0 + minutes * 60)

    def clock(self, n=1, **kw):
        o.attempt_clock(self.orch / "logs" / f"M1.T1-{n}.clock.json", kw.pop("t0", T0), kw.pop("limit", 150), **kw)

    def test_it_counts_down_from_the_limit(self):
        self.clock(t0=T0 + 60)   # the worker started a minute after the attempt: a model was loaded first
        self.assertEqual(self.left(31), {"n": 1, "left": 120 * 60, "limit": 150, "paused": False})
        self.assertEqual(self.left(500)["left"], 0)

    def test_each_attempt_starts_again(self):
        self.clock(ended=True)
        self.clock(2, t0=T0 + 9000)
        got = self.left(151, attempts=2, runs=[{"t0": T0, "t1": T0 + 8990}])
        self.assertEqual((got["n"], got["left"]), (2, 149 * 60))

    def test_a_review_stops_the_clock(self):
        self.clock(waited=120, since=T0 + 600)
        self.assertEqual(self.left(10), {"n": 1, "left": 142 * 60, "limit": 150, "paused": True})
        self.assertEqual(self.left(15)["left"], 142 * 60)

    def test_no_clock_when_no_worker_is_at_work(self):
        self.assertIsNone(self.left(10))
        self.clock()
        self.assertIsNotNone(self.left(10))
        self.assertIsNone(self.left(10, status="done"))
        self.assertIsNone(self.left(10, in_progress=False))
        self.clock(ended=True)
        self.assertIsNone(self.left(10))

    def test_a_file_from_a_run_that_was_stopped_is_not_used(self):
        self.clock(t0=T0 - 900)
        self.assertIsNone(self.left(1))

    def test_a_run_from_before_the_files_uses_the_log(self):
        at = lambda m: time.strftime("[%H:%M:%S]", time.localtime(T0 + m * 60))
        log = self.orch / "logs" / "orchestrator.log"
        log.write_text(f"{at(-9)}   test: old\n{at(-1)} ▶ M1.T1 x (forsøg 1)\n{at(2)}   worker arbejder ... 2 min\n", encoding="utf-8")
        self.assertEqual(self.left(29, run={})["left"], 120 * 60)
        self.assertEqual(self.left(29, run={}, attempts=2)["n"], 2)
        self.assertIsNone(self.left(29, run={}, id="M1.T9"))
        with open(log, "a", encoding="utf-8") as f:
            f.write(f"{at(28)}   test: python t.py\n")
        self.assertIsNone(self.left(29, run={}))

    def test_an_attempt_that_began_before_midnight(self):
        d = time.localtime(T0)
        night = time.mktime((d.tm_year, d.tm_mon, d.tm_mday, 0, 30, 0, 0, 0, -1))
        (self.orch / "logs" / "orchestrator.log").write_text("[23:50:00] ▶ M1.T1 x (forsøg 1)\n", encoding="utf-8")
        self.assertEqual(self.left((night - T0) / 60, run={})["left"], 110 * 60)


class Run(Folder):
    """What _drive_worker writes."""

    def drive(self, minutes, writing=False, review=None):
        now, seen, killed = [T0], [], []
        proc = mock.Mock(pid=1, stdin=mock.Mock(), stdout=iter(()))
        proc.poll.side_effect = lambda: None if (now[0] - T0) / 60 < minutes and not killed else 0
        clock = {"since": None, "total": 40.0}   # an earlier attempt's review

        def sleep(s):
            now[0] += 60
            if review and now[0] == T0 + review[0] * 60:
                clock["since"] = now[0]
            elif review and now[0] == T0 + review[1] * 60:
                clock.update(total=clock["total"] + now[0] - clock["since"], since=None)
        real = o.attempt_clock
        path = self.orch / "a.clock.json"

        def write(*a, **kw):
            real(*a, **kw)
            seen.append(json.loads(path.read_text(encoding="utf-8")))
        with mock.patch.object(o, "time", SimpleNamespace(time=lambda: now[0], sleep=sleep)), \
                mock.patch.object(o.subprocess, "Popen", return_value=proc), mock.patch.object(o, "kill_tree", killed.append), \
                mock.patch.multiple(o, LIVE=None, REVIEW_CLOCK=clock, attempt_clock=write, worker_writing=lambda: writing,
                                    worker_timeout_min=lambda: 150, say=mock.DEFAULT, notify=mock.DEFAULT, check_long_task=mock.DEFAULT):
            o._drive_worker(["x"], "p", False, {}, lambda ext: self.orch / f"a{ext}", SimpleNamespace(proj=self.orch))
        return seen

    def test_start_and_end(self):
        seen = self.drive(5)
        self.assertEqual([(c["t0"], c["limit"], c["waited"], c["ended"]) for c in seen], [(T0, 150, 0, False), (T0, 150, 0, True)])

    def test_the_extra_time_is_shown(self):
        self.assertEqual([c["limit"] for c in self.drive(170, writing=True)], [150, 200, 200])

    def test_a_review_is_told(self):
        seen = self.drive(20, review=(5, 8))
        self.assertEqual([(c["since"], c["waited"]) for c in seen], [(None, 0), (T0 + 300, 0), (None, 180), (None, 180)])


@unittest.skipUnless(shutil.which("node"), "node mangler")
class Header(unittest.TestCase):
    def show(self, clock, after=0):
        src = Path(webview.__file__).read_text(encoding="utf-8")
        part = src[src.index("function clockLeft("):src.index('$("#atm").onclick')]
        mmss = next(l for l in src.splitlines() if l.startswith("function mmss("))
        js = (f"const el = {{}}, $ = () => el, state = {{clock: {json.dumps(clock)}, clockAt: 0}}; Date.now = () => {after * 1000};\n"
              f"{mmss}\n{part}\nclockDraw(); console.log(JSON.stringify(el));")
        r = subprocess.run(["node", "-"], input=js, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_what_it_says(self):
        c = {"n": 1, "left": 6822, "limit": 150, "paused": False}
        self.assertTrue(self.show(None)["hidden"])
        self.assertEqual((self.show(c)["textContent"], self.show(c)["className"]), ("⏳ 113:42", "pill"))
        self.assertEqual(self.show({**c, "n": 2}, 10)["textContent"], "⏳ 113:32 ×2")
        self.assertEqual(self.show({**c, "paused": True}, 10)["textContent"], "⏸ 113:42")
        self.assertEqual([self.show({**c, "left": s})["className"] for s in (1200, 300)], ["pill lo", "pill out"])


if __name__ == "__main__":
    unittest.main()
