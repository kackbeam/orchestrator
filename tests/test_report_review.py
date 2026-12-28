"""The review of analysis reports: which reports, which code is sent, and how findings reach the worker."""
import json, sys, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import orchestrator as o
import report_review as rr
from test_test_review import Project, Reviewer, WholeTask

CODE = """class Wing {
	float Lift(float v) { if (v > 1f) { return v * 5f; } return 0f; }
	float Drag(float v) { return v * 0.02f; }
}
"""
FOUND = {"severity": "important", "statement": "Lift grows with speed", "file": "Wing.cs", "code": "if (v > 1f) {",
         "problem": "gælder kun over 1", "fix": "nævn betingelsen"}


class Keeper(Reviewer):
    def review(self, st, what, system, user, schema):
        self.what, self.user = what, user
        return super().review(st, what, system, user, schema)


class Reports(Project):
    def setUp(self):
        super().setUp()
        for d in ("work/source", "findings"):
            (self.root / d).mkdir(parents=True)
        (self.root / ".gitignore").write_text(".orch/\nwork/\n", encoding="utf-8")
        (self.root / "work/source/Wing.cs").write_text(CODE, encoding="utf-8")
        (self.root / "secret.cs").write_text("class Secret { int hidden = 12345; }", encoding="utf-8")
        self.target("source")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "klar")
        self.task.update(test="python tests\\check_report.py findings\\wing.json", base=self.git("rev-parse", "HEAD"))
        self.report()
        for name, on in (("REVIEW_REPORTS", True), ("REVIEW_TESTS", False)):
            p = mock.patch.object(o, name, on)
            p.start()
            self.addCleanup(p.stop)

    def target(self, mode):
        (self.root / "tests/target.json").write_text(json.dumps({"mode": mode}), encoding="utf-8")

    def report(self, name="wing", summary="Lift grows with speed", **claim):
        c = {"file": "Wing.cs", "symbol": "Wing.Lift", "summary": summary, "confidence": "high",
             "evidence": [{"kind": "code", "value": "return v * 5f;"}], **claim}
        (self.root / f"findings/{name}.json").write_text(json.dumps({"claims": [c], "open_questions": []}), encoding="utf-8")
        (self.root / f"findings/{name}.md").write_text("Wing.cs: " + summary, encoding="utf-8")


class InTheBridge(Reports):
    def test_findings_reach_the_worker_once(self):
        rv = Keeper([dict(FOUND)], [dict(FOUND)])
        code, out = self.answer(rv)
        self.assertEqual(code, 4)
        for part in ("Lift grows with speed", "gælder kun over 1 Koden: `if (v > 1f) {` -> nævn betingelsen", "rapporten"):
            self.assertIn(part, out)
        self.assertNotIn("review af testen", out)
        self.report(summary="Lift grows with speed above 1")
        self.assertEqual(self.answer(rv), (0, "output"))
        self.assertEqual(rv.calls, 2)      # looked at again, but the worker may have rejected it: not sent back
        self.assertEqual(self.task["review_notes"][0]["file"], "findings/wing.json")

    def test_only_the_named_methods_are_sent(self):
        rv = Keeper([])
        self.answer(rv)
        self.assertIn("if (v > 1f)", rv.user)
        self.assertNotIn("0.02f", rv.user)
        self.assertEqual(rv.what, "M1.T1 rapport")

    def test_nothing_outside_the_source_folder_is_sent(self):
        self.report(file="../../secret.cs", symbol="Secret.hidden", evidence=[{"kind": "code", "value": "int hidden = 12345;"}])
        rv = Keeper([dict(FOUND)])
        self.assertEqual(self.answer(rv), (0, "output"))
        self.assertEqual(rv.calls, 0)

    def test_a_finding_without_real_code_is_only_noted(self):
        rv = Keeper([dict(FOUND, code="return v * 99f;")])
        self.assertEqual(self.answer(rv)[0], 0)
        self.assertEqual(self.task["review_notes"][0]["severity"], "minor")

    def test_when_nothing_is_reviewed(self):
        def calls():
            rv = Keeper()
            self.assertEqual(self.answer(rv)[0], 0)
            return rv.calls
        def setup(mode):      # the project's own setup, not a change by the worker: the guard would warn about that
            self.target(mode)
            self.git("commit", "-q", "-m", mode, "--", "tests/target.json")
        with mock.patch.object(o, "REVIEW_REPORTS", False):
            self.assertEqual(calls(), 0)
        setup("native")
        self.assertEqual(calls(), 0)
        setup("source")
        (self.root / "findings/wing.json").write_text("{", encoding="utf-8")      # a broken report never stops the task
        self.assertEqual(calls(), 0)
        self.report()
        self.assertEqual(calls(), 1)

    def test_machine_code_is_named_as_not_reviewed(self):
        for mode, skipped in (("native", True), ("source", False)):
            self.target(mode)
            self.assertEqual(rr.machine_code(self.root), skipped)
        (self.root / "tests/target.json").unlink()
        self.assertFalse(rr.machine_code(self.root))      # not a reverse engineering project

    def test_all_means_the_changed_reports(self):
        self.report("old")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "x")
        self.report("new")
        (self.root / "findings/old.md").write_text("Wing.cs, rettet", encoding="utf-8")
        found = lambda test: rr.changed_reports(self.root, test, o.changed_files(self.st, self.task, "HEAD", staged=False))
        self.assertEqual(found("python tests/check_report.py --all"), ["findings/new.json", "findings/old.json"])
        self.assertEqual(found("python tests/check_report.py findings/new.json; exit 0"), ["findings/new.json"])
        self.assertEqual(found("python tests/test_a.py"), [])


class AfterTheWorker(Reports):
    run_task = WholeTask.run_task

    def test_worker_without_the_bridge_is_sent_back_once(self):
        def worker(n, rv):
            self.report(summary=f"Lift grows with speed, attempt {n}")
        notes = self.run_task(Keeper([dict(FOUND)], [dict(FOUND)]), worker)
        self.assertEqual(len(notes), 2)
        self.assertIn("gælder kun over 1", notes[1])


    def test_worker_may_stand_by_its_report(self):
        rv = Keeper([dict(FOUND)])
        self.assertEqual(len(self.run_task(rv, lambda n, rv: self.assertEqual(self.answer(rv)[0], 4))), 1)
        self.assertEqual(rv.calls, 1)


class Excerpts(unittest.TestCase):
    def test_a_long_method_is_cut_around_the_quotes(self):
        code = "class A {\n\tvoid F() {\n" + "x();\n" * 5000 + "here();\n" + "y();\n" * 5000 + "}\n}"
        spans = rr.pieces(code, rr.check_report.members(code), "A.F", ["here();"])
        self.assertTrue(any("here();" in code[a:b] for a, b in spans))
        self.assertLess(sum(b - a for a, b in spans), 10_000)


if __name__ == "__main__":
    unittest.main()
