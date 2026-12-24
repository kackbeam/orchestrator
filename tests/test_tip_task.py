import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import webview


class TipTaskTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.orch = Path(self.tmp.name) / ".orch"
        self.orch.mkdir()

    def plan(self, *tasks):
        (self.orch / "plan.json").write_text(json.dumps({"milestones": [{"tasks": list(tasks)}]}), encoding="utf-8")

    def running(self):
        with mock.patch.object(webview, "project_running", return_value=True):
            return webview.running_task(self.orch)

    def test_a_skipped_task_with_an_old_mark_is_not_running(self):
        self.plan({"id": "M1.T1", "status": "skipped", "in_progress": True}, {"id": "M2.T1", "status": "pending"})
        self.assertIsNone(self.running())

    def test_the_pending_task_in_progress_is_running(self):
        self.plan({"id": "M1.T1", "status": "skipped", "in_progress": True},
                  {"id": "M2.T1", "status": "pending", "in_progress": True})
        self.assertEqual(self.running(), "M2.T1")


if __name__ == "__main__":
    unittest.main()
