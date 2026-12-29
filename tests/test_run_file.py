"""A stale .orch/RUN.json whose pid Windows gave to an unrelated process must not look like a
running orchestrator, and the web page's nødstop must not kill that process. The supervisor
removes RUN.json when the run ends."""
import io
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
import webview  # noqa: E402


class RunAliveTest(unittest.TestCase):
    def test_this_process_written_after_start_counts(self):
        # pid_alive only accepts Python processes; this test runs in one.
        self.assertTrue(webview.run_alive({"pid": os.getpid(), "started": time.time()}))

    def test_reused_pid_does_not_count(self):
        # RUN.json was written an hour before this process (with the same pid) was created.
        self.assertFalse(webview.run_alive({"pid": os.getpid(), "started": time.time() - 3600}))

    def test_creation_time_is_real(self):
        created = webview.process_started(os.getpid())
        self.assertIsNotNone(created)
        self.assertLess(created, time.time())
        self.assertGreater(created, time.time() - 24 * 3600)

    def test_old_run_file_without_started_falls_back_to_the_pid(self):
        self.assertTrue(webview.run_alive({"pid": os.getpid()}))
        self.assertFalse(webview.run_alive({}))
        self.assertFalse(webview.run_alive(None))

    def test_project_running_and_state_use_it(self):
        with tempfile.TemporaryDirectory() as d:
            orch = Path(d) / ".orch"
            orch.mkdir()
            (orch / "plan.json").write_text('{"goal": "g", "milestones": []}', encoding="utf-8")
            run = orch / "RUN.json"
            run.write_text(json.dumps({"pid": os.getpid(), "started": time.time() - 3600}), encoding="utf-8")
            self.assertFalse(webview.project_running(d))
            self.assertFalse(webview.project_state(orch)["running"])
            run.write_text(json.dumps({"pid": os.getpid(), "started": time.time()}), encoding="utf-8")
            self.assertTrue(webview.project_running(d))


class KillTest(unittest.TestCase):
    """The real /api/kill branch of the web page's POST router."""

    def post_kill(self, orch, dies=True):
        sent = {}
        h = SimpleNamespace(path="/api/kill", headers={"X-Orch": "1", "Content-Length": "2"},
                            rfile=io.BytesIO(b"{}"), _authed=lambda q: True,
                            _send=lambda code, body: sent.update(code=code, body=body))
        with mock.patch.object(webview, "pick_orch", return_value=orch), \
                mock.patch.object(webview.subprocess, "run") as run, \
                mock.patch.object(webview.os, "kill") as kill, mock.patch.object(webview.time, "sleep"):
            if dies:   # the kill is mocked and this process lives on, so say that it worked
                real = webview.run_alive
                p = mock.patch.object(webview, "run_alive", lambda r: not (run.called or kill.called) and real(r))
                p.start()
                self.addCleanup(p.stop)
            webview._route_post(h)
        return sent, run, kill

    def test_nodstop_never_kills_a_process_that_only_reuses_the_pid(self):
        with tempfile.TemporaryDirectory() as d:
            orch = Path(d) / ".orch"
            orch.mkdir()
            (orch / "RUN.json").write_text(json.dumps({"pid": os.getpid(), "started": time.time() - 3600}),
                                           encoding="utf-8")
            sent, run, kill = self.post_kill(orch)
            self.assertEqual(sent["code"], 409)
            run.assert_not_called()
            kill.assert_not_called()

    def test_nodstop_kills_the_real_run(self):
        with tempfile.TemporaryDirectory() as d:
            orch = Path(d) / ".orch"
            orch.mkdir()
            (orch / "RUN.json").write_text(json.dumps({"pid": os.getpid(), "started": time.time()}),
                                           encoding="utf-8")
            sent, run, kill = self.post_kill(orch)
            self.assertEqual(sent["code"], 200)
            self.assertTrue(run.called or kill.called)
            if run.called:
                self.assertIn(str(os.getpid()), run.call_args[0][0])
            self.assertFalse((orch / "RUN.json").exists())

    def test_a_run_that_survives_nodstop_still_counts_as_running(self):
        """RUN.json was deleted anyway, so the project looked stopped and a second run was started beside it."""
        with tempfile.TemporaryDirectory() as d:
            orch = Path(d) / ".orch"
            orch.mkdir()
            (orch / "RUN.json").write_text(json.dumps({"pid": os.getpid(), "started": time.time()}), encoding="utf-8")
            sent, _, _ = self.post_kill(orch, dies=False)
            self.assertEqual(sent["code"], 500)
            self.assertTrue((orch / "RUN.json").exists())
            self.assertFalse((orch / "STOPPED.json").exists())
            self.assertTrue(webview.project_running(d))


class ClearRunFileTest(unittest.TestCase):
    def test_removed_when_it_is_the_childs(self):
        with tempfile.TemporaryDirectory() as d:
            st = SimpleNamespace(dir=Path(d))
            (st.dir / "RUN.json").write_text(json.dumps({"pid": 4242}), encoding="utf-8")
            orchestrator.clear_run_file(st, 4242)
            self.assertFalse((st.dir / "RUN.json").exists())
            orchestrator.clear_run_file(st, 4242)   # already gone: no error

    def test_kept_when_another_run_wrote_it(self):
        with tempfile.TemporaryDirectory() as d:
            st = SimpleNamespace(dir=Path(d))
            (st.dir / "RUN.json").write_text(json.dumps({"pid": 999}), encoding="utf-8")
            orchestrator.clear_run_file(st, 4242)
            self.assertTrue((st.dir / "RUN.json").exists())


if __name__ == "__main__":
    unittest.main()
