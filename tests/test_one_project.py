"""Only one project runs at a time: starting another one asks to pause the first, and a terminal start is refused."""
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
import orchestrator  # noqa: E402
import run_lock  # noqa: E402
import webview  # noqa: E402


class OneProjectTest(unittest.TestCase):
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
        p = mock.patch.object(run_lock, "FILE", self.root / "run.lock")   # not the lock of a real run on this PC
        p.start()
        self.addCleanup(p.stop)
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

    def stop_it(self, proj):
        (proj / ".orch" / "RUN.json").unlink()

    def start(self, proj, **body):
        sent = {}
        h = SimpleNamespace(orch=self.a / ".orch", _send=lambda code, b, **k: sent.update(code=code, body=b))
        webview._route_projects(h, "/api/start", {"id": webview.project_id(proj), **body})
        return sent["code"], sent["body"]

    def test_asks_before_a_second_project(self):
        code, body = self.start(self.b)
        self.assertEqual((code, body["busy"]), (409, "alpha"))
        self.launch.assert_not_called()

    def test_two_never_run_side_by_side(self):
        """Not even when a page from before the choice was removed still asks for it."""
        code, _ = self.start(self.b, parallel=True)
        self.assertEqual(code, 409)
        self.launch.assert_not_called()

    def test_the_same_project_is_not_started_twice(self):
        code, _ = self.start(self.a)
        self.assertEqual(code, 409)
        self.launch.assert_not_called()

    def test_starts_at_once_when_nothing_runs(self):
        self.stop_it(self.a)
        webview.line_edit(webview.project_id(self.b), "add")
        code, body = self.start(self.b)
        self.assertEqual((code, body.get("started")), (200, "beta"))
        self.launch.assert_called_once_with(self.b)
        self.assertEqual(webview.line_read()["ids"], [])    # and it leaves the queue

    def test_pause_first(self):
        code, body = self.start(self.b, after_pause=True)
        self.assertTrue(code == 200 and body["queued"])
        self.assertTrue((self.a / ".orch" / "PAUSE").exists())
        self.assertIsNone(webview.run_queue())
        self.launch.assert_not_called()
        self.stop_it(self.a)
        self.assertEqual(webview.run_queue(), "beta")
        self.launch.assert_called_once_with(self.b)

    def test_the_queue_waits_for_every_other_project(self):
        self.start(self.b, after_pause=True)
        self.run_it(self.c)
        self.assertIsNone(webview.run_queue(finished=self.a))
        self.launch.assert_not_called()
        self.stop_it(self.c)
        self.assertEqual(webview.run_queue(finished=self.a), "beta")    # its own run is over, also with RUN.json left

    def supervise(self, proj):
        said = []
        child = mock.Mock(pid=1, wait=lambda: 0)
        with mock.patch.object(orchestrator, "say", said.append), mock.patch.object(orchestrator, "start_web", return_value=False), \
                mock.patch.object(orchestrator, "after_run"), mock.patch.object(orchestrator.subprocess, "Popen", return_value=child) as run, \
                self.assertRaises(SystemExit) as end:
            orchestrator.supervise(SimpleNamespace(proj=proj, dir=proj / ".orch"))
        return run.called, end.exception.code, " ".join(said)

    def test_a_terminal_start_is_refused_while_another_runs(self):
        started, code, said = self.supervise(self.b)
        self.assertEqual((started, code), (False, 1))
        self.assertIn("alpha kører", said)

    def test_a_terminal_start_works_when_no_other_runs(self):
        self.assertEqual(self.supervise(self.a)[:2], (True, 0))    # its own old RUN.json does not count
        self.stop_it(self.a)
        self.assertEqual(self.supervise(self.b)[:2], (True, 0))

    def test_a_failed_check_does_not_keep_a_project_from_running(self):
        with mock.patch.object(webview, "projects", side_effect=OSError("x")):
            self.assertTrue(self.supervise(self.b)[0])


if __name__ == "__main__":
    unittest.main()
