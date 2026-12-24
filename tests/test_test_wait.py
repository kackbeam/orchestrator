"""The heartbeat says that the worker waits for the test it ordered, or for its review, and only while it does."""
import sys, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import orchestrator as o
from test_test_review import Project

ORDER = {"_call": ("pwsh", '{"command": "python .orch/logs/bridge/koer_test.py"}')}


class TestWait(Project):
    def setUp(self):
        super().setUp()
        self.said = []
        for name, new in (("say", self.said.append), ("LIVE", None), ("BRIDGE_BUSY", None), ("BRIDGE_TEST", {}), ("LAST_BRIDGE_PASS", None),
                          ("tree_fingerprint", lambda st: "t")):
            p = mock.patch.object(o, name, new)
            p.start()
            self.addCleanup(p.stop)
        self.bridge = o.TestBridge(self.st, self.task)
        self.bridge.dir.mkdir(parents=True, exist_ok=True)

    def test_the_test_then_its_review_then_nothing(self):
        for ok in (True, False):
            seen = []
            look = lambda result: lambda *a: (seen.append(o.test_wait(ORDER)), result)[1]
            with mock.patch.object(o, "exec_test", look((ok, "out"))), mock.patch.object(o, "bridge_test_review", look("")), \
                    mock.patch.object(o, "review_test_failure", look("")):
                self.bridge._answer("r1")
            self.assertEqual(seen, ["venter på testresultat · 0 min af op til 30 min", "venter på review af testen · 0 min"])
            self.assertEqual(o.test_wait(ORDER), "")
        self.assertIn("(#1) · venter på testresultat, op til 30 min", self.said[0])

    def test_an_error_does_not_leave_it_waiting(self):
        with mock.patch.object(self.bridge, "_run_and_answer", side_effect=OSError), self.assertRaises(OSError):
            self.bridge._answer("r1")
        self.assertIsNone(o.BRIDGE_BUSY)

    def test_only_when_the_worker_waits(self):
        with mock.patch.object(o, "BRIDGE_BUSY", ("test", o.time.time() - 120)):
            self.assertIn("2 min af", o.test_wait(ORDER))
            self.assertTrue(o.test_wait({"_call": ("wait_agent", "{}")}))
            self.assertEqual(o.test_wait({"_call": ("read", '{"path": "a.py"}')}), "")   # it does something else meanwhile
            self.assertEqual(o.test_wait({}), "")
            with mock.patch.object(o, "LIVE", mock.Mock(active=1)):
                self.assertEqual(o.test_wait(ORDER), "")                                 # the model is writing


if __name__ == "__main__":
    unittest.main()
