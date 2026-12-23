import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import infopanel


def project(folder, log=""):
    orch = Path(folder)
    (orch / "logs").mkdir()
    plan = {"milestones": [{"title": "M1: probe", "status": "approved", "tasks": [
        {"id": "M1.T1", "title": "Mapper", "status": "done"},
        {"id": "M1.T2", "title": "Probe", "status": "pending", "in_progress": True, "started_at": 1000},
        {"id": "M1.T3", "title": "Dokument", "status": "pending"}]}]}
    (orch / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    (orch / "logs" / "orchestrator.log").write_text(log, encoding="utf-8")
    return orch


class InfoPanel(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.orch = project(self.tmp.name, "[10:00:00] ▶ M1.T2 Probe (forsøg 2)\n[10:01:00]   worker arbejder\n"
                                           "[10:02:00]   ✘ testen fejlede\n")

    def facts(self, **state):
        return infopanel.facts(self.orch, {"running": True, "now": 1600, **state})

    def test_facts_come_from_the_plan_and_the_log(self):
        f = self.facts()
        self.assertEqual((f["task"], f["attempt"], f["seconds"], f["state"]), ("M1.T2", 2, 600, "amber"))
        self.assertEqual(f["next"], ["Dokument"])
        self.assertEqual(f["mark"], "✘ testen fejlede")

    def test_a_question_means_the_user_must_act(self):
        f = self.facts(question={"text": "?"})
        self.assertEqual(f["state"], "red")
        self.assertTrue(f["action"].startswith("Ja"))

    def test_planner_is_asked_only_when_something_happened(self):
        f = self.facts()
        self.assertTrue(infopanel.due({}, f, 1000))
        done = {"at": 1000, "sig": f["sig"], "mark": f["mark"]}
        self.assertFalse(infopanel.due(done, f, 1000 + infopanel.EVENT_S))
        self.assertTrue(infopanel.due(done, f, 1000 + infopanel.QUIET_S))
        self.assertTrue(infopanel.due({**done, "mark": "old"}, f, 1000 + infopanel.EVENT_S))
        self.assertFalse(infopanel.due({"working": 990}, f, 1000))
        self.assertFalse(infopanel.due({"error": "x", "tried": 990}, f, 1000))

    def test_a_stopped_project_is_explained_once(self):
        f = infopanel.facts(self.orch, {"running": False, "now": 1600})
        self.assertFalse(infopanel.due({"at": 1, "sig": f["sig"], "mark": "old"}, f, 99999))

    def test_text_about_another_task_is_not_shown(self):
        f = self.facts()
        info = {"at": 1, "sig": ["M1.T1", 1, False, True], "text": infopanel.clean({"opgave": "gammel"})}
        self.assertIsNone(infopanel.view(info, f)["text"])
        info["sig"] = f["sig"]
        self.assertEqual(infopanel.view(info, f)["text"]["opgave"], "gammel")

    def test_the_planner_is_busy_while_its_live_file_is_open(self):
        import time
        live = self.orch / "logs" / "planner-20261223-100000.live.txt"
        live.write_text("Live: review (M1.T2) (deepseek-flash) kl. 10:00:00\n", encoding="utf-8")
        state = {"running": True, "now": time.time()}
        b = infopanel.busy(self.orch, state)
        self.assertEqual((b["planner"]["kind"], b["planner"]["text"]), ("review", "review (M1.T2)"))
        self.assertEqual(b["worker"], {"text": "M1.T2"})
        live.write_text("Live: x (m) kl. 1\n===== slut: 3 tokens på 0.1 min =====\n", encoding="utf-8")
        self.assertIsNone(infopanel.busy(self.orch, state)["planner"])
        self.assertIsNone(infopanel.busy(self.orch, {**state, "question": {"text": "?"}})["worker"])

    def test_a_tip_on_its_way_counts_even_when_nothing_runs(self):
        (self.orch / "PLANNER_TIP.json").write_text(json.dumps({"status": "working", "started": 990}), encoding="utf-8")
        b = infopanel.busy(self.orch, {"running": False, "now": 1000})
        self.assertEqual((b["planner"]["kind"], b["planner"]["seconds"], b["worker"]), ("tip", 10, None))

    def test_answer_is_cut_to_fit_and_odd_types_are_dropped(self):
        out = infopanel.clean({"gjort": ["a"] * 9, "mangler": "ikke en liste", "opgave": "x" * 999})
        self.assertEqual((len(out["gjort"]), out["mangler"], len(out["opgave"])), (4, [], 300))


class TestOutputTest(unittest.TestCase):
    """The panel can only say why a test failed when it gets the test's output."""

    def test_the_newest_test_run_of_the_task(self):
        with tempfile.TemporaryDirectory() as d:
            logs = Path(d)
            self.assertEqual(infopanel.test_output(logs, "M1.T1"), "")
            for i, (name, text) in enumerate((("M1.T1-1.test.txt", "old error"), ("M1.T1-2.bridge1.txt", "KeyError: x"),
                                              ("M1.T1-2.out.txt", "the worker's answer"), ("M1.T10-1.test.txt", "another task"))):
                (logs / name).write_text(text, encoding="utf-8")
                os.utime(logs / name, (1000 + i, 1000 + i))
            self.assertEqual(infopanel.test_output(logs, "M1.T1"), "KeyError: x")


if __name__ == "__main__":
    unittest.main()
