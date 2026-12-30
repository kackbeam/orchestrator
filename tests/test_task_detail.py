"""The task box: how each attempt ended, and what its test said."""
import json
import os
import tempfile
import unittest
from pathlib import Path

import orchestrator
import webview


class Points(unittest.TestCase):
    def test_failed_test_names_what_passed_and_what_failed(self):
        p = webview.test_points("OK 01: a.py\nnoise\nFEJL: b.py exit 1\nValueError: bad\n3 passed, 2 failed\ntests=9 failures=0 errors=0", False)
        self.assertEqual(p, {"ok": ["OK 01: a.py"], "bad": ["FEJL: b.py exit 1", "ValueError: bad", "3 passed, 2 failed"]})

    def test_a_heading_gives_way_to_what_it_lists(self):
        text = "UNIT OK\nFEJLEDE DELE:\n  gba: image_changes_on_a\n  exception: RuntimeError: x\nFejlede dele gemt: findings/e2e_fail_1.txt\nE2E FAILED - se findings/e2e.txt\nnoise"
        self.assertEqual(webview.test_points(text, False), {"ok": ["UNIT OK"], "bad": [
            "gba: image_changes_on_a", "exception: RuntimeError: x", "Fejlede dele gemt: findings/e2e_fail_1.txt", "E2E FAILED - se findings/e2e.txt"]})
        self.assertEqual(webview.test_points("a\nFEJLEDE DELE:\nb", False)["bad"], ["a", "FEJLEDE DELE:", "b"])   # nothing listed: better than nothing

    def test_a_traceback_is_not_a_list(self):
        self.assertEqual(webview.test_points('Traceback (most recent call last):\n  File "a.py", line 1\nValueError: x', False)["bad"],
                         ["Traceback (most recent call last):", "ValueError: x"])

    def test_passed_test_has_no_failures(self):
        p = webview.test_points("FAILED: first try\nALL OK\nALL OK\n", True)
        self.assertEqual(p, {"ok": ["ALL OK"], "bad": []})

    def test_powershell_error_over_two_lines_is_one_message(self):
        text = "At C:\\a.ps1:1 char:2\n+ $p: x\n+ ~~\nVariable is not valid. Use ${} to \ndelimit the name.\n    + CategoryInfo : x\n    + FullyQualifiedErrorId : y\n"
        self.assertEqual(webview.test_points(text, False)["bad"], ["Variable is not valid. Use ${} to delimit the name."])

    def test_failed_test_that_names_nothing_shows_its_last_lines(self):
        p = webview.test_points("one\ntwo\nthree\nthree\n", False)
        self.assertEqual(p["bad"], ["two", "three"])
        self.assertEqual(webview.test_points("", False), {"ok": [], "bad": []})


class Tries(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.orch = Path(tmp.name) / "demo" / ".orch"
        (self.orch / "logs").mkdir(parents=True)

    def log(self, name, text, at):
        f = self.orch / "logs" / name
        f.write_text(text, encoding="utf-8")
        os.utime(f, (at, at))

    def tries(self, **t):
        return webview.task_tries(self.orch, "M1.T1", t)

    def test_interrupted_attempt_does_not_move_the_numbers(self):
        self.log("M1.T1-1.test.txt", "FEJL: x", 1100)
        self.log("M1.T1-2.test.txt", "ALL OK", 1500)
        l = self.tries(attempts=2, runs=[{"t0": 1000, "t1": 1100, "ok": False}, {"t0": 1200, "t1": 1300}, {"t0": 1400, "t1": 1500, "ok": True}])
        self.assertEqual([(x["n"], x["state"]) for x in l], [(1, "bad"), (None, "cut"), (2, "ok")])
        self.assertEqual((l[0]["points"]["bad"], l[2]["points"]["ok"]), (["FEJL: x"], ["ALL OK"]))

    def test_running_attempt(self):
        l = self.tries(attempts=2, in_progress=True, runs=[{"t0": 1000, "t1": 1100, "ok": False}, {"t0": 1200}])
        self.assertEqual([(x["n"], x["state"]) for x in l], [(1, "bad"), (None, "now")])

    def test_an_attempt_whose_answer_was_cut_off_shows_no_test(self):
        self.log("M1.T1-1.test.txt", "FEJL: an older task's", 1100)
        self.log("M1.T1-2.test.txt", "FEJL: y", 1500)
        l = self.tries(attempts=2, runs=[{"t0": 1000, "t1": 1100, "ok": False, "back": "full"}, {"t0": 1400, "t1": 1500, "ok": False}])
        self.assertEqual([(x["n"], x["state"], x["points"] and x["points"]["bad"]) for x in l], [(1, "full", None), (2, "bad", ["FEJL: y"])])

    def test_passed_but_sent_back(self):
        runs = [{"t0": 1000, "t1": 1100, "ok": True}, {"t0": 1200, "t1": 1300, "ok": True}]
        back = lambda **t: [(x["state"], x["back"]) for x in self.tries(attempts=2, **{"runs": runs, **t})]
        self.assertEqual(back(test_review_retry=True), [("back", "review"), ("ok", "")])
        self.assertEqual(back(guard=[{"act": "retry", "t": 1150}], test_review_retry=True), [("back", "guard"), ("ok", "")])
        self.assertEqual(back(), [("back", ""), ("ok", "")])
        self.assertEqual(back(runs=[{**runs[0], "back": "empty"}, runs[1]]), [("back", "empty"), ("ok", "")])

    def test_unstable_test_and_a_log_from_an_older_task(self):
        self.log("M1.T1-1.test.txt", "ALL OK", 500)   # from before this task began
        self.assertIsNone(self.tries(attempts=1, runs=[{"t0": 1000, "t1": 1100, "ok": True}])[0]["points"])
        self.log("M1.T1-1.recheck.txt", "FAILED: b", 1100)
        bad = self.tries(attempts=1, runs=[{"t0": 1000, "t1": 1100, "ok": False}])[0]["points"]["bad"]
        self.assertTrue(bad[0].startswith("USTABIL TEST"))
        self.assertEqual(bad[1], "FAILED: b")

    def test_detail_puts_the_important_findings_first(self):
        notes = [{"severity": "minor", "problem": "a"}, {"severity": "important", "problem": "b", "attempt": 1}]
        (self.orch / "plan.json").write_text(json.dumps({"milestones": [{"title": "M1", "tasks": [
            {"id": "M1.T1", "status": "done", "attempts": 1, "review_notes": notes}]}]}), encoding="utf-8")
        d = webview.task_detail(self.orch, "M1.T1")
        self.assertEqual([(n["problem"], n["attempt"]) for n in d["notes"]], [("b", 1), ("a", None)])
        self.assertEqual(d["tries"], [])


class KeepReview(unittest.TestCase):
    def test_findings_remember_their_attempt(self):
        task, found = {"id": "M1.T1", "attempts": 2}, [{"severity": "minor", "file": "a", "problem": "p", "fix": "f"}]
        orchestrator.keep_review(task, "Test-review", {"findings": found})
        self.assertEqual(task["review_notes"], [{**found[0], "attempt": 2}])


if __name__ == "__main__":
    unittest.main()
