"""Review findings for the planner: product findings first, tests and docs in at most one task."""
import sys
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
        t = text("logger/bailey.py")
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

    def test_finding_that_names_a_product_file_is_a_product_finding(self):
        self.assertFalse(o.is_side_file("tests/test_a.py, logger/bailey.py"))
        self.assertTrue(o.is_side_file("tests/test_a.py (linje 10), README.md"))
        self.assertFalse(o.is_side_file("?"))
        self.assertFalse(o.is_side_file(""))

    def test_minor_findings_are_left_out(self):
        self.assertEqual(text("logger/bailey.py", severity="minor"), "")


if __name__ == "__main__":
    unittest.main()
