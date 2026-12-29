"""Modeltesten venter på grafikkortet: hvilke kørende projekter bruger den lokale model?"""
import io, json, os, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bench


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


if __name__ == "__main__":
    unittest.main()
