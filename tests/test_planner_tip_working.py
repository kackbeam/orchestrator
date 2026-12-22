"""📝 tip sheet: asking for a new tip must hide the previous one at once, so it can't be sent by mistake.

The web page writes a "working" PLANNER_TIP.json the moment the user asks, before the planner
subprocess has even started. Without it the endpoint returned the previous (done) tip, whose send
button then sent the old tip instead of the new one.
"""
import json, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import webview


class PlannerTipWorking(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / ".orch"
        self.dir.mkdir(exist_ok=True)

    def test_a_done_tip_is_replaced_by_working_at_once(self):
        # a previous tip is on disk, done, with a send-ready worker message
        old = {"status": "done", "planner": "deepseek", "tip": "gammelt tip",
               "worker_message": "gammel besked til workeren"}
        (self.dir / "PLANNER_TIP.json").write_text(json.dumps(old), encoding="utf-8")
        (self.dir / "settings.json").write_text(json.dumps({"planner": "local"}), encoding="utf-8")

        webview.planner_tip_working(self.dir, "ryd op i rapporterne")

        t = webview.planner_tip_state(self.dir)
        self.assertEqual(t["status"], "working")          # no send button is shown for a working tip
        self.assertEqual(t["planner"], "local")           # the project's chosen planner
        self.assertEqual(t["question"], "ryd op i rapporterne")
        self.assertNotIn("worker_message", t)             # the old send-ready text is gone

    def test_unknown_planner_falls_back_to_deepseek(self):
        (self.dir / "settings.json").write_text(json.dumps({"planner": "sludder"}), encoding="utf-8")
        webview.planner_tip_working(self.dir, "")
        self.assertEqual(webview.planner_tip_state(self.dir)["planner"], "deepseek")


if __name__ == "__main__":
    unittest.main()
