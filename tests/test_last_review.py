"""Review findings for the planner: product findings first, tests and docs in at most one task."""
import sys
import tempfile
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import orchestrator as o  # noqa: E402


def text(*files, severity="important"):
    found = [{"file": f, "problem": "p", "fix": "x", "severity": severity} for f in files]
    return o.last_review(types.SimpleNamespace(data={"milestones": [
        {"status": "done", "review": {"findings": found}}, {"status": "approved"}]}))


class LastReviewTest(unittest.TestCase):
    def test_product_only(self):
        t = text("logger/main.py")
        self.assertIn("fix these first", t)
        self.assertNotIn("at most ONE task", t)

    def test_tests_and_docs_only(self):
        t = text("tests/test_m43_all.py", "HANDOVER.md", "docs/wiki/Home.md", "findings/x.txt")
        self.assertNotIn("fix these first", t)
        self.assertIn("at most ONE task", t)

    def test_mixed_keeps_every_finding_once(self):
        t = text("dashboard/web.py", "tests\\test_a.py")
        self.assertLess(t.index("dashboard/web.py"), t.index("at most ONE task"))
        self.assertLess(t.index("at most ONE task"), t.index("tests\\test_a.py"))
        self.assertEqual(t.count("- "), 2)

    def red(self, review=None, log="FAILED: søgning mangler", **gate):
        with tempfile.TemporaryDirectory() as d:
            logs = Path(d)
            if log:
                (logs / "M1.T1-1.doktjek-igen.txt").write_text(log, encoding="utf-8")
            m = {"status": "done", "doc_gate": {"ok": False, "failed": ["M1.T1"], "note": "", **gate}, "tasks": [
                {"id": "M1.T1", "title": "søgning", "test": "python t1.py", "attempts": 1},
                {"id": "M1.T2", "title": "filtre", "test": "python t2.py", "attempts": 1}]}
            if review is not None:
                m["review"] = {"findings": review}
            return o.last_review(types.SimpleNamespace(logs=logs, data={"milestones": [m, {"status": "approved"}]}))

    def test_a_red_test_reaches_the_planner_whatever_the_review_said(self):
        minor = [{"file": "a.py", "problem": "p", "fix": "x", "severity": "minor"}]
        for review in (None, [], minor):
            t = self.red(review)
            for part in ("RED TEST", "M1.T1 søgning", "python t1.py", "FAILED: søgning mangler", "never delete, skip or weaken"):
                self.assertIn(part, t)
            self.assertNotIn("M1.T2", t)

    def test_a_red_test_comes_before_the_findings(self):
        t = self.red([{"file": "a.py", "problem": "p", "fix": "x", "severity": "important"}])
        self.assertLess(t.index("RED TEST"), t.index("fix these first"))

    def test_a_red_test_without_a_log_is_still_told(self):
        t = self.red(log="")
        self.assertIn("python t1.py", t)
        self.assertNotIn("Its output", t)

    def test_a_test_that_only_the_new_documentation_broke_is_not_red(self):
        self.assertEqual(self.red(ok=True, note="analyse.md urørt"), "")     # the text was undone, so the test passes

    def test_finding_that_names_a_product_file_is_a_product_finding(self):
        self.assertFalse(o.is_side_file("tests/test_a.py, logger/main.py"))
        self.assertTrue(o.is_side_file("tests/test_a.py (linje 10), README.md"))
        self.assertFalse(o.is_side_file("?"))
        self.assertFalse(o.is_side_file(""))

    def test_minor_findings_are_left_out(self):
        self.assertEqual(text("logger/main.py", severity="minor"), "")


if __name__ == "__main__":
    unittest.main()
