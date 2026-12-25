"""📝 tip sheet: asking for a new tip must hide the previous one at once, so it can't be sent by mistake.

The web page writes a "working" PLANNER_TIP.json the moment the user asks, before the planner
subprocess has even started. Without it the endpoint returned the previous (done) tip, whose send
button then sent the old tip instead of the new one.
"""
import json, os, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import orchestrator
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

    def test_the_chosen_planner_is_asked_without_a_window(self):
        (self.dir / "settings.json").write_text(json.dumps({"planner": "local"}), encoding="utf-8")
        with mock.patch.object(webview.subprocess, "Popen") as popen:
            webview.ask_planner(self.dir)
        cmd = popen.call_args.args[0]
        self.assertEqual(cmd[cmd.index("--planner") + 1], "local")
        self.assertEqual(popen.call_args.kwargs["creationflags"], getattr(webview.subprocess, "CREATE_NO_WINDOW", 0))

    def test_unknown_planner_falls_back_to_deepseek(self):
        (self.dir / "settings.json").write_text(json.dumps({"planner": "sludder"}), encoding="utf-8")
        webview.planner_tip_working(self.dir, "")
        self.assertEqual(webview.planner_tip_state(self.dir)["planner"], "deepseek")

    def test_the_waiting_time_is_told(self):
        webview.planner_tip_working(self.dir, "")
        self.assertEqual(webview.planner_tip_state(self.dir)["waited"], 0)
        self.write(status="working", started=time.time() - 75)
        self.assertIn(webview.planner_tip_state(self.dir)["waited"], (75, 76))

    def write(self, **data):
        (self.dir / "PLANNER_TIP.json").write_text(json.dumps(data), encoding="utf-8")

    def test_stop_ends_the_process_and_drops_the_tip(self):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(p.kill)
        webview.planner_tip_working(self.dir, "")
        with mock.patch.dict(webview._TIP_PROCS, {str(self.dir): p}, clear=True):
            webview.planner_tip_stop(self.dir)
            self.assertIsNotNone(p.wait(10))
            self.assertEqual(webview._TIP_PROCS, {})
        self.assertIsNone(webview.planner_tip_state(self.dir))

    def test_stop_keeps_a_tip_that_was_ready_just_before(self):
        self.write(status="done", tip="færdigt tip")
        webview.planner_tip_stop(self.dir)
        self.assertEqual(webview.planner_tip_state(self.dir)["tip"], "færdigt tip")

    def tip(self, tip_id, during=lambda: None, message="m"):
        """Run the tip command itself with a planner that answers; during() happens while it thinks."""
        def answer(*a, **k):
            during()
            return {"tip": "nyt tip", "why": "w", "worker_message": message}
        st = SimpleNamespace(dir=self.dir, logs=self.dir, data={"milestones": []})
        with mock.patch.multiple(orchestrator, DeepSeekPlanner=mock.Mock(), pcall=mock.Mock(side_effect=answer), say=mock.Mock(),
                                 project_context=mock.Mock(return_value="")), mock.patch.dict(os.environ, {"ORCH_TIP_ID": tip_id}):
            orchestrator.cmd_tip(st, "deepseek", "")
            return orchestrator.pcall.call_count

    def test_the_answer_to_a_stopped_tip_is_thrown_away(self):
        tip_id = webview.planner_tip_working(self.dir, "")
        self.tip(tip_id)
        self.assertEqual(webview.planner_tip_state(self.dir)["tip"], "nyt tip")
        tip_id = webview.planner_tip_working(self.dir, "")
        self.tip(tip_id, during=lambda: webview.planner_tip_stop(self.dir))
        self.assertIsNone(webview.planner_tip_state(self.dir))
        self.assertEqual(self.tip(tip_id), 0)                         # stopped before it began: nothing is asked
        old, new = webview.planner_tip_working(self.dir, "a"), webview.planner_tip_working(self.dir, "b")
        self.tip(old)
        self.assertEqual((webview.planner_tip_state(self.dir)["id"], webview.planner_tip_state(self.dir)["status"]), (new, "working"))

    def sent(self):
        return [(t["text"], t["task"]) for t in webview.read_json(self.dir / "TIPS.json") or []]

    def test_a_ready_tip_goes_to_the_worker_by_itself(self):
        with mock.patch.object(webview, "running_task", return_value="M1.T2"):
            self.tip(webview.planner_tip_working(self.dir, ""), message="brug  den\ngamle log")
        self.assertEqual(self.sent(), [("brug den gamle log", "M1.T2")])
        t = webview.planner_tip_state(self.dir)
        self.assertTrue(t["sent"])                                    # so the sheet has no send button
        webview.tip_add(self.dir, "", remove=webview.read_json(self.dir / "TIPS.json")[0]["id"])
        self.assertFalse(webview.planner_tip_state(self.dir)["sent"])   # taken back: it can be edited and sent again

    def test_with_no_task_running_the_next_task_gets_the_tip(self):
        self.tip(webview.planner_tip_working(self.dir, ""))
        self.assertEqual(self.sent(), [("m", None)])

    def test_a_tip_that_is_not_for_the_worker_is_only_shown(self):
        self.tip(webview.planner_tip_working(self.dir, ""), message=" ")
        t = webview.planner_tip_state(self.dir)
        self.assertEqual((self.sent(), t["sent"], t["kept"], t["tip"]), ([], None, "no_message", "nyt tip"))

    def test_a_tip_for_a_task_that_ended_meanwhile_is_not_sent(self):
        with mock.patch.object(webview, "running_task", side_effect=["M1.T2", "M1.T3"]):
            self.tip(webview.planner_tip_working(self.dir, ""))
        self.assertEqual((self.sent(), webview.planner_tip_state(self.dir)["kept"]), ([], "other_task"))

    def test_a_stopped_tip_is_not_sent(self):
        self.tip(webview.planner_tip_working(self.dir, ""), during=lambda: webview.planner_tip_stop(self.dir))
        self.assertEqual(self.sent(), [])

    def test_a_tip_from_the_command_line_is_only_shown(self):
        self.tip("")
        self.assertEqual((self.sent(), webview.planner_tip_state(self.dir)["tip"]), ([], "nyt tip"))


if __name__ == "__main__":
    unittest.main()
