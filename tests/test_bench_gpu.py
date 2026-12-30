"""Modeltesten venter på grafikkortet: hvilke kørende projekter bruger den lokale model?"""
import io, json, os, sys, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bench
import orchestrator
import webview


class GpuBusy(unittest.TestCase):
    def busy(self, settings, log="", alive=True):
        with tempfile.TemporaryDirectory() as d:
            orch = Path(d) / "spil" / ".orch"
            (orch / "logs").mkdir(parents=True)
            (orch / "RUN.json").write_text(json.dumps({"pid": 1, "worker": "dsh"}), encoding="utf-8")
            (orch / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
            (orch / "logs" / "orchestrator.log").write_text(log, encoding="utf-8")
            (Path(d) / "projects.json").write_text(json.dumps({"projects": [{"path": str(orch.parent)}]}), encoding="utf-8")
            with mock.patch.object(bench, "HERE", Path(d)), mock.patch.object(bench, "pid_alive", return_value=alive):
                return bench.gpu_busy()

    def test_a_local_worker_uses_the_card(self):
        self.assertEqual(self.busy({"worker": "dsh", "cloud": "reviews"}), "spil")
        self.assertEqual(self.busy({"worker": "dsh", "cloud": "reviews"}, alive=False), "")

    def test_cloud_only_and_claude_leave_the_card_free(self):
        self.assertEqual(self.busy({"worker": "dsh", "cloud": "only"}), "")
        self.assertEqual(self.busy({"worker": "claude", "cloud": "reviews"}), "")

    def test_a_local_planner_uses_the_card_also_with_claude_as_worker(self):
        self.assertEqual(self.busy({"worker": "claude", "planner": "local"}), "spil")

    def test_the_local_task_still_running_after_a_change_to_claude_counts(self):
        log = "[10:00:00] ▶ M1.T1 Noget (forsøg 1) 🛠 dsh · strata-qwen4-35b-128k\n"
        self.assertEqual(self.busy({"worker": "claude"}, log), "spil")
        self.assertEqual(self.busy({"worker": "claude"}, log + "[10:09:00] ▶ M1.T1 Noget (forsøg 1) 🟠 claude-sonnet\n"), "")


class LetsGoFirst(unittest.TestCase):
    """The queue starts the next test when this one no longer runs, so the model must be gone by then."""

    M = "strata-inkling-2-mini-128k"

    def run_main(self, work):
        import orchestrator as o
        seen = []
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.multiple(bench, BENCH=Path(d), STATUS=Path(d) / "status.json", run_worker_bench=work,
                                    unload_model=lambda name: seen.append(json.loads(bench.STATUS.read_text(encoding="utf-8")))), \
                mock.patch.object(bench.WATCH, "start"), \
                mock.patch.object(bench, "open", lambda *a, **k: io.StringIO(), create=True), \
                mock.patch.object(bench.strata_server, "installed", return_value=[self.M]), \
                mock.patch.multiple(o, WORKER=o.WORKER, ask=o.ask, notify=o.notify), \
                mock.patch.dict(os.environ), \
                mock.patch.object(sys, "argv", ["bench.py", "worker", "--kind", "local", "--model", self.M, "--cases", "W6"]), \
                mock.patch.object(sys, "stdout", io.StringIO()), mock.patch.object(sys, "stderr", io.StringIO()):
            try:
                bench.main()
            except RuntimeError:
                pass
            end = json.loads(bench.STATUS.read_text(encoding="utf-8"))
        return seen, end

    def test_the_model_is_released_before_the_test_says_it_is_done(self):
        seen, end = self.run_main(lambda *a: None)
        self.assertEqual([x["running"] for x in seen], [True])
        self.assertEqual((end["running"], end["phase"]), (False, "færdig"))

    def test_also_when_the_test_breaks(self):
        def broken(*a):
            raise RuntimeError("i stykker")
        seen, end = self.run_main(broken)
        self.assertEqual([x["running"] for x in seen], [True])
        self.assertEqual((end["running"], end["phase"]), (False, "stoppet: i stykker"))


class WaitsForTheCard(unittest.TestCase):
    """The model before was stopped in the middle of an answer, and Strata had not let go of the graphics card yet."""

    M = "neutrino-2-128k"
    BUSY = "Strata slipper ikke grafikkortet"

    def setUp(self):
        self.now, self.phases = 1000.0, []

    def sleep(self, s):
        self.now += s

    def patched(self, start, **server):
        return (mock.patch.multiple(bench.strata_server, start=start, **server),
                mock.patch.multiple(bench, say=lambda *a: None, write_status=lambda **kw: self.phases.append(kw.get("phase"))),
                mock.patch.multiple(bench.time, time=lambda: self.now, sleep=self.sleep))

    def test_it_tries_again_and_only_counts_the_start_itself(self):
        answers = [self.BUSY, self.BUSY, None]

        def start(say, model):
            self.now += 5
            return answers.pop(0)
        a, b, c = self.patched(start)
        with a, b, c:
            self.assertEqual(bench.start_model(self.M), 5)
        self.assertEqual(answers, [])
        self.assertTrue(all(webview.bench_waiting({"phase": p}) for p in self.phases) and self.phases)   # not on the task's clock

    def test_it_gives_up_with_the_reason(self):
        a, b, c = self.patched(lambda say, model: self.BUSY)
        with a, b, c, self.assertRaisesRegex(bench.NotStarted, "kunne ikke starte: " + self.BUSY):
            bench.start_model(self.M)
        self.assertGreaterEqual(self.now - 1000, bench.READY_S)

    def test_a_model_on_ollama_waits_until_strata_has_let_go(self):
        released = [False, True]
        a, b, c = self.patched(mock.Mock(side_effect=AssertionError), loaded=lambda: True, release=lambda: released.pop(0))
        with a, b, c:
            bench.start_model("qwen3-coder-64k:latest")
        self.assertEqual(released, [])

    def test_a_task_whose_model_never_started_is_not_measured(self):
        worker = mock.Mock(side_effect=AssertionError("the worker must not run"))
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d, mock.patch.multiple(
                bench, BENCH=Path(d), RESULTS=Path(d) / "results.jsonl", STATUS=Path(d) / "status.json", o=orchestrator,
                wait_for_gpu=lambda: None, say=lambda *a: None, READY_S=0), \
                mock.patch.object(bench.strata_server, "start", return_value=self.BUSY), \
                mock.patch.multiple(orchestrator, run_worker=worker, start_live=lambda st: None, LIVE=None, CURRENT_TASK=None, say=lambda *a, **k: None):
            bench.run_worker_bench(SimpleNamespace(kind="local", model=self.M), bench.bc.pick("worker", "W1"), "r")
            got = json.loads((Path(d) / "results.jsonl").read_text(encoding="utf-8"))
        self.assertEqual((got["down"], got["down_reason"], got["attempts"]), (True, "kunne ikke starte: " + self.BUSY, 0))


if __name__ == "__main__":
    unittest.main()
