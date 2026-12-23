"""The Plan tab: the goal can be changed while the project is stopped."""
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import webview


class GoalEdit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(webview._LAUNCHED.clear)
        self.orch = Path(self.tmp.name) / "demo" / ".orch"
        self.orch.mkdir(parents=True)
        self.write({"goal": "# Mål\nførst", "offset": 3, "milestones": []})

    def write(self, plan):
        (self.orch / "plan.json").write_text(json.dumps(plan), encoding="utf-8")

    def plan(self):
        return json.loads((self.orch / "plan.json").read_text(encoding="utf-8"))

    def save(self, text, sig=None):
        return webview.goal_save(self.orch, {"text": text, "sig": sig or webview.goal_info(self.orch)["sig"]})

    def test_a_new_project_gets_the_changed_goal(self):
        code, out = self.save("# Mål\r\nførst\r\n- også æøå\n\n")
        self.assertEqual((code, out["goal"]), (200, "# Mål\nførst\n- også æøå"))
        self.assertEqual(self.plan(), {"goal": "# Mål\nførst\n- også æøå", "offset": 3, "milestones": []})
        self.assertEqual(webview.goal_info(self.orch)["sig"], out["sig"])
        self.assertEqual(webview.project_state(self.orch)["goal"], out["goal"])

    def test_the_milestones_are_kept(self):
        ms = [{"title": "M1: x", "status": "done", "tasks": [{"id": "M1.T1", "status": "done"}]}]
        self.write({"goal": "g", "milestones": ms})
        self.assertEqual(self.save("ny")[0], 200)
        self.assertEqual(self.plan(), {"goal": "ny", "milestones": ms})

    def test_refused_while_the_project_runs(self):
        (self.orch / "RUN.json").write_text(json.dumps({"pid": os.getpid(), "started": time.time()}), encoding="utf-8")
        self.assertEqual(self.save("ny")[0], 409)
        self.assertEqual(self.plan()["goal"], "# Mål\nførst")

    def test_refused_while_a_run_is_starting(self):
        with mock.patch.object(webview.subprocess, "Popen"):
            webview.launch_run(self.orch.parent)
        self.assertEqual(self.save("ny")[0], 409)
        webview._LAUNCHED[webview.project_id(self.orch.parent)] -= webview.LAUNCH_WAIT + 1   # it never got going
        self.assertEqual(self.save("ny")[0], 200)

    def test_a_goal_changed_elsewhere_is_not_overwritten(self):
        sig = webview.goal_info(self.orch)["sig"]
        self.write({"goal": "en anden", "milestones": []})
        code, out = self.save("ny", sig)
        self.assertEqual((code, out["changed"]), (409, True))
        self.assertEqual(self.plan()["goal"], "en anden")

    def test_empty_too_long_and_missing_plan(self):
        self.assertEqual(self.save("  \n")[0], 400)
        self.assertEqual(self.save("x" * (webview.GOAL_MAX + 1))[0], 400)
        (self.orch / "plan.json").unlink()
        self.assertEqual(self.save("ny", "x")[0], 409)
        self.assertFalse((self.orch / "plan.json").exists())

    def test_a_long_goal_gets_through_the_router(self):
        text = "æ" * 60000     # more than the 20000 bytes other requests may have
        data = json.dumps({"text": text, "sig": webview.goal_info(self.orch)["sig"]}, ensure_ascii=False).encode("utf-8")
        sent = {}
        h = SimpleNamespace(path="/api/goal", headers={"X-Orch": "1", "Content-Length": str(len(data))},
                            rfile=io.BytesIO(data), _authed=lambda q: True,
                            _send=lambda code, body: sent.update(code=code, body=body))
        with mock.patch.object(webview, "pick_orch", return_value=self.orch):
            webview._route_post(h)
        self.assertEqual(sent["code"], 200)
        self.assertEqual(webview.goal_info(self.orch)["goal"], text)


if __name__ == "__main__":
    unittest.main()
