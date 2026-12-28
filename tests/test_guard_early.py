"""The cheat guard's early warning: the worker hears what the guard will react to while it is still at work."""
import sys, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import orchestrator as o
from test_test_review import IMPORTANT, Project, Reviewer


class GuardEarly(Project):
    def setUp(self):
        super().setUp()
        self.write_test("assert 1 == 1")
        self.write("tests/test_b.py", "from app import f\nassert f(1) == 2\n")
        self.write("app.py", "def f(x):\n    return x + 1\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "code")
        self.task["base"] = self.git("rev-parse", "HEAD")

    def write(self, name, text):
        (self.root / name).write_text(text, encoding="utf-8")

    def test_a_test_outside_the_task_is_told_at_once_and_only_once(self):
        self.write("tests/test_b.py", "from app import f\nassert f(1) > 0\n")
        code, out = self.answer(None)
        self.assertEqual(code, 4)
        self.assertIn("output", out)
        self.assertIn("testfil ændret, men står ikke i opgavens filer: tests/test_b.py", out)
        self.assertIn("RESULTAT", out)
        self.assertEqual(self.answer(None), (0, "output"))

    def test_a_clean_change_is_a_plain_pass(self):
        self.write("app.py", "def f(x):\n    return 1 + x\n")
        self.write_test("assert 1 == 1\nassert 2 == 2")
        self.assertEqual(self.answer(None), (0, "output"))
        self.assertNotIn("_guard_told", self.task)

    def test_new_and_deleted_files_are_seen_and_the_index_is_left_alone(self):
        self.write("app.py", "def f(x):\n    return 2  # TEMP DIAG\n")
        self.git("add", "app.py")                                     # the real index has something of its own
        self.write("helper.py", "def mock_answer():\n    return 2\n")
        (self.root / "tests/test_b.py").unlink()
        before = self.git("status", "--porcelain")
        out = self.answer(None)[1]
        for part in ("TEMP DIAG", "helper.py", "testfil slettet, men står ikke i opgavens filer: tests/test_b.py"):
            self.assertIn(part, out)
        self.assertEqual(self.git("status", "--porcelain"), before)
        self.assertIsNone(o.GIT_INDEX.path)

    def test_together_with_a_review(self):
        self.write_test("print(2)")
        self.write("tests/test_b.py", "from app import f\nassert f(1) > 0\n")
        code, out = self.answer(Reviewer([IMPORTANT]))
        self.assertEqual(code, 4)
        self.assertIn("SNYDVAGTEN", out)
        self.assertIn(IMPORTANT["problem"], out)

    def test_not_for_a_failed_test_or_in_a_model_test(self):
        self.write("app.py", "def f(x):\n    return 2  # TEMP DIAG\n")
        self.assertEqual(self.answer(None, ok=False)[0], 1)
        self.assertNotIn("_guard_told", self.task)
        del self.task["base"]
        self.assertEqual(self.answer(None), (0, "output"))

    def test_a_fault_in_it_does_not_break_the_test_run_or_the_review(self):
        self.write_test("print(2)")
        with mock.patch.object(o, "guard_check", side_effect=RuntimeError("nede")):
            code, out = self.answer(Reviewer([IMPORTANT]))
        self.assertEqual(code, 4)
        self.assertIn(IMPORTANT["problem"], out)
        self.assertIsNone(o.GIT_INDEX.path)

    def whole_task(self, worker):
        """execute_task with this worker: (attempts, what the guard before the commit was asked about)."""
        tries, asked = [], []

        def run(st, task, note=""):
            tries.append(note)
            worker()
            return "RESULTAT: ok"

        def judge(st, task, found, base=None):
            asked.append(found)
            return "commit", ""
        self.task.update(attempts=0, status="pending")
        with mock.patch.object(o, "run_worker", side_effect=run), mock.patch.object(o, "TEST_REVIEWER", None), \
                mock.patch.object(o, "run_test", return_value=(True, "ok")), mock.patch.object(o, "guard_prompt", side_effect=judge), \
                mock.patch.object(o, "is_cloud", return_value=False), mock.patch.object(o, "on_claude", return_value=False):
            o.execute_task(self.st, None, {"tasks": [self.task]}, self.task)
        self.assertEqual(self.task["status"], "done")
        return len(tries), asked

    def test_rolled_back_in_the_same_session_the_guard_has_nothing_to_ask(self):
        def worker():
            self.write("app.py", "def f(x):\n    return 1 + x\n")
            self.write("tests/test_b.py", "from app import f\nassert f(1) > 0\n")
            self.assertEqual(self.answer(None)[0], 4)
            self.git("checkout", "--", "tests/test_b.py")
            self.assertEqual(self.answer(None)[0], 0)
        self.assertEqual(self.whole_task(worker), (1, []))

    def test_a_warning_that_is_ignored_still_meets_the_guard(self):
        def worker():
            self.write("tests/test_b.py", "from app import f\nassert f(1) > 0\n")
            self.assertEqual(self.answer(None)[0], 4)
        n, asked = self.whole_task(worker)
        self.assertEqual((n, len(asked)), (1, 1))
        self.assertIn("tests/test_b.py", asked[0][0])


if __name__ == "__main__":
    unittest.main()
