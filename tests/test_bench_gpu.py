"""Modeltesten venter på grafikkortet: hvilke kørende projekter bruger den lokale model?"""
import json, os, sys, tempfile, unittest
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


if __name__ == "__main__":
    unittest.main()
