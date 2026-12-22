"""The planner's context gauge: what each planner reports, and what is saved for the web page."""
import json, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import orchestrator as o
import webview

SCHEMA = {"required": ["a"]}


class PlannerContextTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.orch = Path(tmp.name) / ".orch"; self.logs = self.orch / "logs"; self.logs.mkdir(parents=True)
        for p in (mock.patch.object(o, "PLANNER_LIVE_DIR", self.logs), mock.patch.object(o, "say")):
            p.start(); self.addCleanup(p.stop)

    def saved(self):
        f = self.logs / "planner-context.json"
        return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None

    def test_local_planner(self):
        answer = {"message": {"content": '{"a": 1}'}, "prompt_eval_count": 7000, "eval_count": 2000}
        with mock.patch.object(o, "ollama_chat", return_value=answer):
            self.assertEqual(o.pcall(o.LocalPlanner(), "plan", "s", "u", SCHEMA), {"a": 1})
        s = self.saved()
        self.assertEqual((s["used"], s["of"], s["planner"], s["label"]), (9000, 65536, "local", "plan"))
        self.assertEqual(webview.project_state(self.orch)["planner_context"]["used"], 9000)

    def deepseek(self, cls):
        p = cls.__new__(cls); p.model = "deepseek-flash"
        answer = {"choices": [{"message": {"content": '{"a": 1}'}}], "usage": {"prompt_tokens": 30000, "completion_tokens": 1000}}
        with mock.patch.object(cls, "_chat", return_value=answer), mock.patch.object(o, "spend"), mock.patch.object(o, "ledger"):
            o.pcall(p, "plan", "s", "u", SCHEMA)

    def test_deepseek_planner(self):
        self.deepseek(o.DeepSeekPlanner)
        self.assertEqual((self.saved()["used"], self.saved()["of"]), (31000, 1024 * 1024))

    def test_a_review_does_not_count(self):
        self.deepseek(o.CloudReviewer)
        self.assertIsNone(self.saved())

    def test_claude_result(self):
        r = {"usage": {"input_tokens": 10, "cache_creation_input_tokens": 20000, "cache_read_input_tokens": 5000, "output_tokens": 990},
             "modelUsage": {"small": {"outputTokens": 5, "contextWindow": 200000}, "big": {"outputTokens": 990, "contextWindow": 1000000}}}
        self.assertEqual(o.claude_context(r), {"used": 26000, "of": 1000000, "model": "big"})
        self.assertEqual(o.claude_context({"usage": {"input_tokens": 5}}, "opus")["of"], 1024 * 1024)
        self.assertIsNone(o.claude_context({}))

    def test_no_data_and_a_failed_call(self):
        p = mock.Mock(); p.name = "local"; p.call.side_effect = RuntimeError("down")
        with self.assertRaises(RuntimeError):
            o.pcall(p, "plan")
        self.assertIsNone(self.saved())
        self.assertIsNone(webview.project_state(self.orch)["planner_context"])


if __name__ == "__main__":
    unittest.main()
