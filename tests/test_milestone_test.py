"""Run a milestone's test again from the Plan tab. The tests are real commands in a real project, started as the page does it."""
import json, os, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import milestone_test as mt
import orchestrator as o
import webview


def task(tid, test, status="done"):
    return {"id": tid, "title": "opgave " + tid, "prompt": "p", "test": test, "status": status, "attempts": 1}


class Choose(unittest.TestCase):
    def test_the_last_passed_test_is_last_and_a_shared_command_runs_once(self):
        m = {"tasks": [task("T1", "a"), task("T2", "b"), task("T3", "a"), task("T4", "c", "failed"), task("T5", "")]}
        self.assertEqual([t["id"] for t in mt.tasks_of(m)], ["T2", "T3"])

    def test_milestone_numbers_follow_the_offset(self):
        plan = {"offset": 2, "milestones": [{"title": "a"}, {"title": "b"}]}
        self.assertEqual(mt.milestone(plan, 4)["title"], "b")
        self.assertIsNone(mt.milestone(plan, 2))
        self.assertIsNone(mt.milestone(plan, 5))


@unittest.skipUnless(os.name == "nt", "PowerShell")
class Runs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.p = Path(tmp.name).resolve() / "demo"
        self.orch = self.p / ".orch"
        (self.orch / "logs").mkdir(parents=True)
        (self.p / "ok.py").write_text("print('alt er grønt')\n", encoding="utf-8")
        (self.p / "bad.py").write_text("print('gate 3 er rød'); raise SystemExit(1)\n", encoding="utf-8")
        (self.p / "slow.py").write_text("import time; print('i gang', flush=True); time.sleep(60)\n", encoding="utf-8")
        (self.p / "writes.py").write_text("open('rapport.txt', 'w').write('x'); open('ok.py', 'a').write('#')\n", encoding="utf-8")
        for a in (["init", "-q"], ["config", "user.name", "t"], ["config", "user.email", "t@example.invalid"], ["add", "ok.py", "bad.py", "slow.py", "writes.py"],
                  ["commit", "-qm", "start"]):
            subprocess.run(["git", "-C", str(self.p), *a], check=True, capture_output=True)
        self.plan([task("M1.T1", "python bad.py"), task("M1.T2", "python ok.py")])

    def plan(self, tasks, title="M1: del"):
        (self.orch / "plan.json").write_text(json.dumps({"goal": "g", "milestones": [{"title": title, "status": "done", "tasks": tasks}]}), encoding="utf-8")

    def gate(self):
        return webview.milestone_detail(self.orch, 1)["gate"]

    def wait(self, want=lambda s: s["status"] != "working"):
        end = time.time() + 40
        while time.time() < end:
            s = webview.project_state(self.orch)["milestone_test"]
            if want(s):
                return s
            time.sleep(0.2)
        self.fail("the test never got there")

    def test_the_last_test_runs_and_its_output_is_shown(self):
        self.assertEqual((self.gate()["last"]["test"], self.gate()["count"], self.gate()["run"]), ("python ok.py", 2, None))
        plan = (self.orch / "plan.json").read_bytes()
        self.assertEqual(mt.start(self.orch, 1)[0], 200)
        s = self.wait()
        self.assertEqual((s["number"], s["status"], s["ok"]), (1, "done", True))
        r = self.gate()["run"]
        self.assertEqual([(x["id"], x["status"]) for x in r["items"]], [("M1.T2", "ok")])
        self.assertIn("alt er grønt", r["items"][0]["out"])
        self.assertEqual(r["changed"], [])
        self.assertEqual((self.orch / "plan.json").read_bytes(), plan)

    def test_all_tests_run_also_after_one_that_fails(self):
        mt.start(self.orch, 1, True)
        self.assertFalse(self.wait()["ok"])
        self.assertEqual([(x["id"], x["status"]) for x in self.gate()["run"]["items"]], [("M1.T1", "failed"), ("M1.T2", "ok")])
        self.assertIn("gate 3 er rød", self.gate()["run"]["items"][0]["out"])

    def test_files_the_test_changed_are_told(self):
        (self.p / "mine.txt").write_text("not from the test", encoding="utf-8")
        self.plan([task("M1.T1", "python writes.py")])
        mt.start(self.orch, 1)
        self.wait()
        self.assertEqual(self.gate()["run"]["changed"], ["ok.py", "rapport.txt"])

    def test_stop_ends_the_test_and_what_it_started(self):
        self.plan([task("M1.T1", "python slow.py"), task("M1.T2", "python ok.py")])
        mt.start(self.orch, 1, True)
        self.wait(lambda s: mt.read(self.orch)["1"]["items"][0]["status"] == "running")
        self.assertEqual(mt.start(self.orch, 1)[0], 409)   # one at a time
        t = time.time()
        self.assertEqual(mt.stop(self.orch)[0], 200)
        self.assertEqual(self.wait()["status"], "stopped")
        self.assertLess(time.time() - t, 20)
        self.assertEqual([x["status"] for x in self.gate()["run"]["items"]], ["stopped", "stopped"])
        self.assertEqual(mt.stop(self.orch)[0], 409)

    def test_a_working_project_is_left_alone_but_not_one_that_waits_for_the_user(self):
        state = {"running": True, "question": None}
        with mock.patch.object(webview, "project_state", return_value=state), mock.patch.object(mt.subprocess, "Popen") as popen:
            self.assertEqual(mt.start(self.orch, 1)[0], 409)
            popen.assert_not_called()
            state["question"] = {"text": "Planlæg næste?"}
            self.assertEqual(mt.start(self.orch, 1)[0], 200)
            popen.assert_called_once()

    def test_a_run_that_was_cut_off_is_not_shown_as_working(self):
        run = {"id": "x", "number": 1, "title": "M1: del", "status": "working", "started": time.time() - 99, "pid": None, "changed": [],
               "items": [{"id": "M1.T2", "title": "t", "status": "running"}]}
        mt.write(self.orch, run)
        self.assertEqual((mt.state(self.orch)["status"], self.gate()["run"]["items"][0]["status"]), ("stopped", "stopped"))

    def test_the_result_of_a_replaced_milestone_is_not_shown(self):
        mt.start(self.orch, 1)
        self.wait()
        self.plan([task("M1.T1", "python ok.py")], title="M1: noget andet")
        self.assertIsNone(self.gate()["run"])

    def test_no_passed_test_nothing_to_run(self):
        self.plan([task("M1.T1", "python ok.py", "failed")])
        self.assertIsNone(self.gate())
        self.assertEqual((mt.start(self.orch, 1)[0], mt.start(self.orch, 9)[0]), (404, 404))

    def test_a_run_waits_for_the_test_also_after_an_answer(self):
        self.plan([task("M1.T1", "python slow.py")])
        mt.start(self.orch, 1)
        self.wait(lambda s: s["now"] == "M1.T1")
        said = []

        def heard(text):   # the user is told; then the test is stopped
            said.append(mt.working(self.orch))
            mt.stop(self.orch)
        with mock.patch.object(o, "_ask", return_value="j"), mock.patch.object(o, "ANSWER_DIR", self.orch), mock.patch.object(o, "say", heard):
            self.assertEqual(o.ask("Godkend milepælen?"), "j")
            self.assertEqual((said, mt.working(self.orch)), ([True], False))
            with mock.patch.object(mt, "wait", side_effect=InterruptedError) as wait:
                self.assertRaises(InterruptedError, o.cmd_run, o.State(self.p), "deepseek")
                wait.assert_called_once()

    def test_only_the_page_can_start_it(self):
        st = o.State(self.p)
        self.assertRaises(SystemExit, mt.run, o, st, 1, "")


if __name__ == "__main__":
    unittest.main()
