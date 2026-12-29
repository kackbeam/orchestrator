"""The lock a run holds: one run at a time, also when RUN.json is lost, and free again when the process dies.
The other run is a real process of its own."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import orchestrator  # noqa: E402
import run_lock  # noqa: E402
import webview  # noqa: E402

RUN = """import sys, pathlib
sys.path.insert(0, sys.argv[1])
import run_lock
run_lock.FILE = pathlib.Path(sys.argv[2])
print(run_lock.acquire(sys.argv[3], wait=float(sys.argv[4])), flush=True)
sys.stdin.read()
"""


class RunLockTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.a, self.b = self.root / "alpha", self.root / "beta"
        for d in (self.a, self.b):
            (d / ".orch").mkdir(parents=True)
            (d / ".orch" / "plan.json").write_text('{"goal": "g", "milestones": []}', encoding="utf-8")
        projects = self.root / "projects.json"
        projects.write_text(json.dumps({"projects": [{"path": str(self.a)}, {"path": str(self.b)}]}), encoding="utf-8")
        for target, name, value in ((run_lock, "FILE", self.root / "run.lock"), (webview, "PROJECTS_FILE", projects)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(run_lock.release)

    def other_run(self, proj, wait=5):
        p = subprocess.Popen([sys.executable, "-c", RUN, str(ROOT), str(run_lock.FILE), str(proj), str(wait)],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(self.end, p)
        return p, p.stdout.readline().strip()

    def end(self, p):
        if p.poll() is None:
            p.kill()
        p.wait()
        p.stdin.close()
        p.stdout.close()

    def start(self, proj):
        sent = {}
        h = SimpleNamespace(orch=self.a / ".orch", _send=lambda code, b, **k: sent.update(code=code, body=b))
        with mock.patch.object(webview, "launch_run") as launch:
            webview._route_projects(h, "/api/start", {"id": webview.project_id(proj)})
        return sent["code"], launch.called

    def test_a_run_counts_also_when_run_json_is_lost(self):
        p, got = self.other_run(self.a)
        self.assertEqual(got, "True")
        self.assertTrue(webview.project_running(self.a))
        self.assertFalse(webview.project_running(self.b))
        self.assertTrue(webview.project_state(self.a / ".orch")["running"])
        self.assertEqual(webview.project_state(self.b / ".orch")["other_running"], "alpha")
        for proj in (self.a, self.b):
            self.assertEqual(self.start(proj), (409, False))

    def test_free_again_when_the_process_is_killed(self):
        p, _ = self.other_run(self.a)
        self.end(p)
        self.assertIsNone(run_lock.holder(webview.pid_alive))
        self.assertFalse(webview.project_running(self.a))
        self.assertEqual(self.start(self.b), (200, True))

    def test_only_one_process_gets_it(self):
        self.assertTrue(run_lock.acquire(self.a))
        self.assertEqual(self.other_run(self.a, wait=0.3)[1], "False")
        run_lock.release()
        self.assertEqual(self.other_run(self.b)[1], "True")

    def test_a_second_run_from_a_terminal_is_refused(self):
        self.other_run(self.a)
        said = []
        with mock.patch.object(orchestrator, "say", said.append), mock.patch.object(orchestrator, "other_project", return_value=None), \
                mock.patch.object(orchestrator, "start_web") as web, mock.patch.object(orchestrator.subprocess, "Popen") as run, \
                self.assertRaises(SystemExit):
            orchestrator.supervise(SimpleNamespace(proj=self.a, dir=self.a / ".orch"))
        run.assert_not_called()
        web.assert_not_called()
        self.assertIn("alpha kører allerede", said[0])

    def test_a_refused_run_leaves_the_other_runs_files_and_the_queue_alone(self):
        child = mock.Mock(pid=1, wait=lambda: orchestrator.BUSY_EXIT)
        with mock.patch.object(orchestrator, "other_project", return_value=None), mock.patch.object(orchestrator, "start_web"), \
                mock.patch.object(orchestrator, "clear_run_file") as clear, mock.patch.object(orchestrator, "after_run") as after, \
                mock.patch.object(orchestrator.subprocess, "Popen", return_value=child), self.assertRaises(SystemExit):
            orchestrator.supervise(SimpleNamespace(proj=self.a, dir=self.a / ".orch"))
        clear.assert_not_called()
        after.assert_not_called()


if __name__ == "__main__":
    unittest.main()
