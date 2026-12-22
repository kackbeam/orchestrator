"""The Plan tab: details of any milestone, and what the page is allowed to change."""
import copy
import json
import tempfile
import unittest
from pathlib import Path

import webview


class MilestoneDetail(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.orch = Path(self.tmp.name) / "demo" / ".orch"
        self.orch.mkdir(parents=True)

    def write(self, plan, wishes=()):
        (self.orch / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
        (self.orch / "WISHES.json").write_text(json.dumps(list(wishes)), encoding="utf-8")

    def plan(self):
        return {"goal": "g", "offset": 2, "milestones": [
            {"title": "M3: Base", "status": "done", "rationale": "why", "finished_at": 50,
             "review": {"summary": "fine", "findings": [{"severity": "minor", "file": "a.py", "problem": "p", "fix": "f"}, "junk"]},
             "wishes": [{"id": "w1", "planned": True}, {"id": "gone", "planned": True}],
             "tasks": [{"id": "M3.T1", "title": "One", "status": "done", "attempts": 2, "result": "x" * 5000,
                        "runs": [{"t0": 1, "t1": 9, "ok": True}], "review_notes": [{"severity": "important", "problem": "q"}]}]},
            {"title": "M4: Next", "status": "approved", "tasks": [{"id": "M4.T1", "title": "Two", "status": "pending"}]}]}

    def test_old_milestone_has_all_details(self):
        self.write(self.plan(), [{"id": "w1", "text": "a wish", "at": 1, "status": "planned"}])
        d = webview.milestone_detail(self.orch, 3)
        self.assertEqual((d["number"], d["status"], d["rationale"], d["finished"]), (3, "done", "why", 50))
        self.assertEqual([w["text"] for w in d["wishes"]], ["a wish"])   # a deleted wish is left out
        self.assertEqual([f["problem"] for f in d["review"]["findings"]], ["p"])
        t = d["tasks"][0]
        self.assertEqual((t["attempts"], len(t["result"]), t["notes"][0]["problem"]), (2, 1500, "q"))

    def test_numbers_outside_the_plan(self):
        self.write(self.plan())
        for n in (0, 1, 2, 5, 99999):
            self.assertIsNone(webview.milestone_detail(self.orch, n), n)

    def test_empty_or_missing_plan(self):
        self.assertIsNone(webview.milestone_detail(self.orch, 1))
        self.write({})
        self.assertIsNone(webview.milestone_detail(self.orch, 1))

    def test_sparse_milestone_and_no_review(self):
        self.write({"milestones": [{"title": "M1: x", "status": "proposed", "review": "bad"}]})
        d = webview.milestone_detail(self.orch, 1)
        self.assertEqual((d["tasks"], d["wishes"], d["review"], d["rationale"]), ([], [], None, ""))

    def test_the_shared_plan_is_not_changed(self):
        self.write(self.plan())
        before = copy.deepcopy(webview.read_plan(self.orch))
        webview.milestone_detail(self.orch, 3)
        webview.project_state(self.orch)
        self.assertEqual(webview.read_plan(self.orch), before)

    def test_same_task_rows_as_the_status_poll(self):
        self.write(self.plan())
        self.assertEqual(webview.project_state(self.orch)["milestone"]["tasks"],
                         webview.milestone_detail(self.orch, 4)["tasks"])


if __name__ == "__main__":
    unittest.main()
