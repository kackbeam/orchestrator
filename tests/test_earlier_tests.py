"""Two guards against blaming the wrong thing for a red test:
1. After a task's own test passes, the tests of the milestone's earlier tasks run too, so a task that breaks an older
   test is sent back at once instead of being found by the milestone's closing gate.
2. test_reads_docs() tells whether the documentation step can have made a test red at all."""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import orchestrator  # noqa: E402

GODOT = r"& 'C:\Tools\Godot_console.exe' --headless --path app --script res://tests/test_flow.gd"


def make_state(root, milestones=()):
    d = root / ".orch"
    (d / "logs").mkdir(parents=True, exist_ok=True)
    data = {"goal": "g", "milestones": list(milestones)}
    return SimpleNamespace(proj=root, dir=d, logs=d / "logs", data=data, save=lambda: None,
                           current=lambda: next((m for m in data["milestones"] if m["status"] != "done"), None))


class TestReadsDocs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.st = make_state(self.root)
        (self.root / "app" / "tests").mkdir(parents=True)
        (self.root / "app" / "ui").mkdir(parents=True)
        (self.root / "app" / "ui" / "screen_title.gd").write_text("extends Node2D\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def reads(self, command):
        return orchestrator.test_reads_docs(self.st, {"test": command})

    def flow(self, body):
        (self.root / "app" / "tests" / "test_flow.gd").write_text(body, encoding="utf-8")

    def test_a_godot_test_that_only_loads_code_does_not_read_the_docs(self):
        self.flow('extends SceneTree\nconst S = preload("res://ui/screen_title.gd")\n')
        self.assertFalse(self.reads(GODOT))

    def test_a_script_that_names_handover_reads_the_docs(self):
        self.flow('extends SceneTree\nvar t = FileAccess.open("res://../HANDOVER.md", FileAccess.READ)\n')
        self.assertTrue(self.reads(GODOT))

    def test_the_second_level_counts_too(self):
        (self.root / "app" / "ui" / "screen_title.gd").write_text('var a = "analyse.md"\n', encoding="utf-8")
        self.flow('extends SceneTree\nconst S = preload("res://ui/screen_title.gd")\n')
        self.assertTrue(self.reads(GODOT))

    def test_a_script_that_is_not_found_counts_as_reading(self):
        self.assertTrue(self.reads(GODOT))           # test_flow.gd does not exist

    def test_a_glob_over_markdown_counts_as_reading(self):
        (self.root / "check.py").write_text("import glob\nprint(glob.glob('*.md'))\n", encoding="utf-8")
        self.assertTrue(self.reads("python check.py"))

    def test_unclear_commands_count_as_reading(self):
        self.assertTrue(self.reads("python -m pytest tests"))
        self.assertTrue(self.reads("echo ok"))
        self.assertTrue(self.reads("python tools/check_docs.py HANDOVER.md"))


class EarlierTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.m = {"title": "M2", "status": "in_progress", "tasks": [
            {"id": "T1", "status": "done", "title": "rules", "test": "a"},
            {"id": "T2", "status": "done", "title": "flow", "test": "b"},
            {"id": "T3", "status": "done", "title": "same test", "test": "b"},
            {"id": "T4", "status": "skipped", "title": "dropped", "test": "c"},
            {"id": "T5", "status": "pending", "title": "now", "test": "d"},
            {"id": "T6", "status": "pending", "title": "later", "test": "e"}]}
        self.st = make_state(self.root, [self.m])
        self.task = self.m["tasks"][4]

    def tearDown(self):
        self.tmp.cleanup()

    def run_with(self, results):
        """results: test command -> list of exit results in order (True = green)."""
        ran = []

        def exec_test(st, t, tag, cancel=None):
            ran.append((t["id"], tag))
            return results[t["test"]].pop(0), f"output of {t['id']}"
        with mock.patch.object(orchestrator, "exec_test", exec_test), mock.patch.object(orchestrator, "say", lambda *_: None):
            ok, note = orchestrator.run_earlier_tests(self.st, self.m, self.task)
        return ok, note, ran

    def test_only_done_tasks_each_test_once_and_not_the_task_itself(self):
        self.assertEqual([t["id"] for t in orchestrator.earlier_test_tasks(self.m, self.task)], ["T1", "T2"])

    def test_all_green(self):
        ok, note, ran = self.run_with({"a": [True], "b": [True]})
        self.assertTrue(ok)
        self.assertEqual(note, "")
        self.assertEqual([r[0] for r in ran], ["T1", "T2"])

    def test_a_broken_older_test_sends_the_task_back(self):
        ok, note, ran = self.run_with({"a": [True], "b": [False, False]})
        self.assertFalse(ok)
        self.assertEqual(ran, [("T1", "tidligere-T5"), ("T2", "tidligere-T5"), ("T2", "tidligere-T5-igen")])
        self.assertIn("T2 (flow)", note)
        self.assertIn("output of T2", note)
        self.assertIn("aldrig svagere", note)          # the worker may update an outdated test, never weaken it

    def test_a_test_that_fails_once_does_not_send_it_back(self):
        ok, _, _ = self.run_with({"a": [False, True], "b": [True]})
        self.assertTrue(ok)

    def test_the_first_task_has_nothing_to_run(self):
        self.m["tasks"] = [self.task]
        with mock.patch.object(orchestrator, "exec_test", side_effect=AssertionError("ran a test")):
            self.assertEqual(orchestrator.run_earlier_tests(self.st, self.m, self.task), (True, ""))

    def test_off_switch_exists(self):
        self.assertTrue(isinstance(orchestrator.EARLIER_TESTS, bool))


if __name__ == "__main__":
    unittest.main()
