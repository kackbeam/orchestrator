"""The shared web page: one at a time, down when the user stops it, and started again by the watchdog when it closes."""
import os, re, subprocess, sys, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import orchestrator as o
import webview


class Served(Exception):
    """The page would have started."""


class WebService(unittest.TestCase):
    @classmethod
    def setUpClass(cls):   # a live process that stands in for the page
        cls.page = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        cls.addClassCleanup(cls.page.wait)
        cls.addClassCleanup(cls.page.kill)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pid, self.off = Path(tmp.name) / "web-service.pid", Path(tmp.name) / "web-service.off"
        self.said, self.killed, self.popen = [], [], mock.Mock()
        for obj, name, val in ((o, "WEB_PID", self.pid), (o, "WEB_OFF", self.off), (o, "say", self.said.append),
                               (webview, "serve", mock.Mock(side_effect=Served)), (o.subprocess, "run", self.run_cmd), (o.subprocess, "Popen", self.popen)):
            p = mock.patch.object(obj, name, val)
            p.start()
            self.addCleanup(p.stop)
        self.task = 1   # what schtasks answers: 1 when there is no watchdog

    def run_cmd(self, cmd, **kw):
        if cmd[0] == "taskkill":
            self.killed.append((cmd, self.off.exists()))
            return SimpleNamespace(returncode=0)
        self.assertEqual(cmd, ["schtasks", "/Run", "/TN", o.WEB_TASK])
        return SimpleNamespace(returncode=self.task)

    def web(self, *flags):
        """Did the page start?"""
        args = {k: k in flags for k in ("stop", "restart", "auto", "wait")}
        try:
            o.cmd_web(None, SimpleNamespace(port=None, **args))
        except Served:
            return True
        return False

    def running(self):
        self.pid.write_text(str(self.page.pid), encoding="utf-8")

    def test_the_watchdog_starts_a_page_that_closed(self):
        self.assertTrue(self.web("wait", "auto"))
        self.assertEqual(self.pid.read_text(), str(os.getpid()))

    def test_only_one_at_a_time(self):
        self.running()
        self.assertFalse(self.web("wait", "auto"))
        self.assertEqual(self.pid.read_text(), str(self.page.pid))

    def test_a_reused_pid_is_not_the_page(self):
        """After a restart of the PC the old pid may be any program."""
        self.running()
        os.utime(self.pid, (1000, 1000))      # written long before that program started
        self.assertTrue(self.web("wait", "auto"))

    def test_stopped_by_the_user_stays_stopped(self):
        self.running()
        self.web("stop")
        self.assertEqual(self.killed, [(["taskkill", "/F", "/PID", str(self.page.pid)], True)])   # never /T, and the watchdog knows first
        self.assertFalse(self.web("wait", "auto"))
        self.assertTrue(self.web("wait"))                     # started by hand
        self.assertFalse(self.off.exists())                   # and the watchdog looks after it again

    def test_restart(self):
        for task, popen in ((0, 0), (1, 1)):                  # through the watchdog, or without one as before
            with self.subTest(task=task):
                self.killed.clear()
                self.popen.reset_mock()
                self.task = task
                self.running()
                self.web("restart")
                self.assertEqual([c for c, _ in self.killed], [["taskkill", "/F", "/PID", str(self.page.pid)]])
                self.assertEqual(self.popen.call_count, popen)
                self.assertFalse(self.off.exists())

    def test_a_run_that_ends_hands_the_page_over(self):
        self.off.write_text("x", encoding="utf-8")
        self.task = 0
        self.assertTrue(o.start_web_service())
        self.assertFalse(self.off.exists())                   # or the watchdog would do nothing
        self.popen.assert_not_called()

    def test_the_script_makes_the_task_the_code_asks_for(self):
        ps = (ROOT / "autostart.ps1").read_text(encoding="utf-8")
        self.assertEqual(re.search(r"^\$task = '([^']+)'", ps, re.M)[1], o.WEB_TASK)
        self.assertIn("web --wait --auto", ps)
        self.assertIn("-MultipleInstances IgnoreNew", ps)
        self.assertRegex(ps, r"-Priority 5\b")                # the default would slow down the projects started from the page
        self.assertTrue(ps.isascii())                         # Windows PowerShell reads a file without a BOM as ANSI


if __name__ == "__main__":
    unittest.main()
