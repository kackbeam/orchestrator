"""Starting a project from the web page while another one runs: ask first, then side by side or after a pause."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import webview  # noqa: E402


class StartParallelTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.a, self.b, self.c = (self.project(n) for n in ("alpha", "beta", "gamma"))
        files = {"PROJECTS_FILE": "projects.json", "QUEUE_FILE": "start-queue.json", "LINE_FILE": "project-queue.json"}
        for name, f in files.items():
            p = mock.patch.object(webview, name, self.root / f)
            p.start()
            self.addCleanup(p.stop)
        webview.PROJECTS_FILE.write_text(json.dumps(
            {"projects": [{"path": str(x)} for x in (self.a, self.b, self.c)]}), encoding="utf-8")
        p = mock.patch.object(webview, "launch_run")
        self.launch = p.start()
        self.addCleanup(p.stop)
        self.run_it(self.a)

    def project(self, name):
        d = self.root / name
        (d / ".orch").mkdir(parents=True)
        (d / ".orch" / "plan.json").write_text('{"goal": "g", "milestones": []}', encoding="utf-8")
        return d

    def run_it(self, proj, **more):
        (proj / ".orch" / "RUN.json").write_text(
            json.dumps({"pid": os.getpid(), "started": time.time(), **more}), encoding="utf-8")

    def settings(self, proj, **s):
        (proj / ".orch" / "settings.json").write_text(json.dumps(s), encoding="utf-8")

    def start(self, proj, **body):
        sent = {}
        h = SimpleNamespace(orch=self.a / ".orch", _send=lambda code, b, **k: sent.update(code=code, body=b))
        webview._route_projects(h, "/api/start", {"id": webview.project_id(proj), **body})
        return sent["code"], sent["body"]

    def test_asks_before_a_second_project(self):
        code, body = self.start(self.b)
        self.assertEqual((code, body["busy"], body["running"]), (409, "alpha", ["alpha"]))
        self.assertTrue(body["notes"])
        self.launch.assert_not_called()

    def test_parallel_starts_and_leaves_the_other_alone(self):
        code, body = self.start(self.b, parallel=True)
        self.assertEqual((code, body.get("started")), (200, "beta"))
        self.launch.assert_called_once_with(self.b)
        self.assertEqual(list((self.a / ".orch").glob("PAUSE*")), [])

    def test_parallel_does_not_start_the_same_project_twice(self):
        code, _ = self.start(self.a, parallel=True)
        self.assertEqual(code, 409)
        self.launch.assert_not_called()

    def test_pause_first_still_works(self):
        code, body = self.start(self.b, after_pause=True)
        self.assertTrue(code == 200 and body["queued"])
        self.assertTrue((self.a / ".orch" / "PAUSE").exists())
        self.launch.assert_not_called()

    def test_parallel_after_queueing_undoes_the_pause(self):
        self.start(self.b, after_pause=True)
        self.start(self.b, parallel=True)
        self.assertFalse((self.a / ".orch" / "PAUSE").exists())
        self.assertFalse(webview.QUEUE_FILE.exists())

    def test_parallel_keeps_another_projects_place_in_the_queue(self):
        self.start(self.b, after_pause=True)
        self.start(self.c, parallel=True)
        self.assertTrue((self.a / ".orch" / "PAUSE").exists())
        self.assertEqual(webview.read_json(webview.QUEUE_FILE)["name"], "beta")

    def test_parallel_leaves_the_line(self):
        webview.line_edit(webview.project_id(self.b), "add")
        self.start(self.b, parallel=True)
        self.assertEqual(webview.line_read()["ids"], [])

    def notes(self):
        return " ".join(webview.parallel_notes(self.b, [self.a]))

    def test_warnings_follow_the_settings(self):
        self.settings(self.a, worker="claude")
        self.settings(self.b, worker="dsh", cloud="only")
        self.assertNotIn("grafikkortet", self.notes())
        self.assertNotIn("abonnementets", self.notes())
        self.settings(self.b, worker="claude")
        self.assertIn("abonnementets", self.notes())
        self.settings(self.a, worker="dsh", cloud="auto")
        self.settings(self.b, planner="local", worker="claude")
        self.assertIn("grafikkortet", self.notes())

    def test_start_options_of_a_running_project_count(self):
        self.run_it(self.a, worker="dsh", cloud_only=True)
        self.assertFalse(webview.project_load(self.a)["local"])


if __name__ == "__main__":
    unittest.main()
