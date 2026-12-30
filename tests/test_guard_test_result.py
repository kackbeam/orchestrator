"""The guard and its review get the result of the newest sandbox-less test run from the orchestrator itself."""
import sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import orchestrator as o
from test_test_review import Project


class Result(Project):
    def setUp(self):
        super().setUp()
        self.reviewer, self.final = mock.Mock(), {}
        self.reviewer.review.return_value = {"summary": "Testen er bestået.", "findings": []}   # wrong, as it once was
        self.state = "tree-1"
        for name, new in (("say", mock.Mock()), ("TEST_REVIEWER", None), ("REVIEWER", None), ("LAST_BRIDGE_PASS", None), ("BRIDGE_TEST", {}),
                          ("LIVE", object()), ("LOOP_STATE", self.st), ("LOOP_FINAL", self.final), ("CURRENT_TASK", self.task),
                          ("tips_for", lambda i: []), ("work_diff", lambda *a: "diff"), ("tree_fingerprint", lambda st: self.state)):
            p = mock.patch.object(o, name, new)
            p.start()
            self.addCleanup(p.stop)
        self.task.setdefault("base", "abc")
        self.bridge = o.TestBridge(self.st, self.task)
        self.bridge.dir.mkdir(parents=True, exist_ok=True)

    def do_run(self, ok, out="output", todo="", seen=None):
        def run(st, task, name, cancel):
            if seen is not None:
                seen.append(o.test_state(st, task)[0])
            return ok, out
        with mock.patch.object(o, "exec_test", run), mock.patch.object(o, "bridge_test_review", lambda *a: todo):
            self.bridge._answer("r1")

    def now(self):
        return o.test_state(self.st, self.task)

    def test_not_run_running_failed_passed(self):
        self.assertIn("ikke kørt", self.now()[0])
        seen = []
        self.do_run(False, "[FAIL] f.2", seen=seen)
        self.assertIn("ikke færdig", seen[0])
        self.assertIn("#1", self.now()[0])
        self.assertIn("FEJLEDE", self.now()[0])
        self.assertIn("[FAIL] f.2", self.now()[1])
        self.do_run(True)
        self.assertIn("#2", self.now()[0])
        self.assertIn("bestod", self.now()[0])
        self.assertNotIn("FEJLEDE", self.now()[0])

    def test_passed_but_a_review_wants_more(self):
        self.do_run(True, todo="\nRet x")
        self.assertIn("review fandt noget", self.now()[0])

    def test_changed_files_and_another_attempt(self):
        self.do_run(True)
        self.assertNotIn("ændret siden", self.now()[0])
        self.state = "tree-2"
        self.assertIn("ændret siden", self.now()[0])
        self.task["attempts"] = self.task.get("attempts", 0) + 1
        self.assertIn("ikke kørt", self.now()[0])

    def test_a_run_over_the_limit_does_not_hide_the_result(self):
        self.do_run(False)
        self.bridge.runs = o.BRIDGE_MAX_RUNS
        self.do_run(True)
        self.assertIn("FEJLEDE", self.now()[0])
        self.assertEqual(self.bridge.stop(), o.BRIDGE_MAX_RUNS)   # the refused one is not counted

    def test_the_last_allowed_run_is_run_and_counted(self):
        self.bridge.runs = o.BRIDGE_MAX_RUNS - 1
        self.do_run(True)
        self.assertIn("bestod", self.now()[0])
        self.assertEqual(self.bridge.stop(), o.BRIDGE_MAX_RUNS)

    def test_the_tip_says_that_it_failed_even_when_the_review_is_wrong(self):
        self.do_run(False, "[FAIL] f.2")
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "e.jsonl"
            path.write_text("{}", encoding="utf-8")
            self.assertTrue(o.loop_help(self.final, "x", path))          # the fixed tip, before the review
            self.assertIn("FEJLEDE", o.live_tip())
            with mock.patch.object(o, "REVIEWER", self.reviewer):
                o._loop_review(self.st, self.task, self.final, "x", path)
        tip = o.live_tip()
        self.assertIn("FEJLEDE", tip)
        self.assertLess(tip.index("FEJLEDE"), tip.index("Testen er bestået."))
        user = self.reviewer.review.call_args[0][3]
        self.assertIn("# TESTENS RESULTAT", user)
        self.assertIn("[FAIL] f.2", user)


if __name__ == "__main__":
    unittest.main()
