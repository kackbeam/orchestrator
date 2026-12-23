"""💡 tips with a local planner: free cloud models first, the local model as the last way out. No network."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import opencode_worker as oc  # noqa: E402
import orchestrator as o  # noqa: E402

TIP = {"tip": "Gem først", "why": "Det går i stå", "worker_message": "Skriv filen nu"}
# as OpenCode wrote it on 23 December 2026
LIMIT = {"type": "error", "error": {"type": "provider.free-limit", "status": 429, "retryAfterMs": 4011000,
                                    "message": "Free usage limit reached. Connect a provider or subscribe to OpenCode Go to keep going, or switch models."}}


class Tips(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.st = o.State(tmp.name)
        self.st.data = {"goal": "En app", "milestones": []}
        self.st.dir.mkdir(exist_ok=True)

    def order(self, planner="local", cli="oc.exe", key="k"):
        with mock.patch.object(oc, "find_cli", lambda: cli), mock.patch.object(o, "cloud_config", lambda p: {"key": key}), \
                mock.patch.dict(os.environ, {"ORCH_GEMINI_PLANNER_MODEL": ""}):
            return [(w, m) for w, m, _ in o.tip_planners(planner)]

    def test_order(self):
        self.assertEqual(self.order(), [("opencode", "deepseek-v4.1-flash-free"), ("gemini", "gemini-3.8-flash"), ("gemini", "gemini-3.6-flash"),
                                        ("gemini", "gemini-3.5-flash-lite"), ("local", "")])
        self.assertEqual(self.order(cli=None, key=""), [("local", "")])
        self.assertEqual(self.order("claude"), [("claude", "")])   # a cloud planner is quick enough itself

    def tip(self, *answers):
        ways = [(f"p{i}", "m", mock.Mock()) for i in range(len(answers))]
        with mock.patch.object(o, "tip_planners", lambda name: ways), mock.patch.object(o, "pcall", side_effect=answers), \
                mock.patch.object(o, "say") as say:
            o.cmd_tip(self.st, "local", "")
        return json.loads((self.st.dir / "PLANNER_TIP.json").read_text(encoding="utf-8")), [c.args[0] for c in say.call_args_list]

    def test_the_next_one_answers_when_the_first_refuses(self):
        t, said = self.tip(RuntimeError("Free usage limit reached"), TIP)
        self.assertEqual((t["status"], t["planner"], t["tip"]), ("done", "p1", "Gem først"))
        self.assertIn("Free usage limit reached", said[0])

    def test_all_refuse(self):
        t, _ = self.tip(RuntimeError("a"), RuntimeError("b"))
        self.assertEqual((t["status"], t["error"]), ("error", "b"))

    def ask(self, *events, rc=0):
        run = mock.Mock(return_value=(rc, "".join(json.dumps(e) + "\n" for e in events), ""))
        with mock.patch.object(oc, "find_cli", lambda: "oc.exe"), mock.patch.object(o, "run_capped", run), mock.patch.object(o, "say"), \
                mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "hemmelig"}):
            try:
                return o.OpenCodePlanner().call("s", "spørgsmål", o.TIP_SCHEMA), run
            except RuntimeError as e:
                return str(e), run

    def test_opencode_answers_without_tools_and_keys(self):
        r, run = self.ask({"type": "text", "part": {"text": "```json\n" + json.dumps(TIP) + "\n```"}})
        self.assertEqual(r, TIP)
        env = run.call_args.kwargs["env"]
        self.assertNotIn("DEEPSEEK_API_KEY", env)
        p = json.loads(env["OPENCODE_CONFIG_CONTENT"])["permission"]
        self.assertEqual((set(p.values()), p["*"]), ({"deny"}, "deny"))
        self.assertIn("spørgsmål", run.call_args.kwargs["stdin_text"])
        self.assertIn("opencode/deepseek-v4.1-flash-free", run.call_args.args[0])

    def test_a_refusal_is_not_asked_again(self):
        r, run = self.ask(LIMIT)
        self.assertIn("Free usage limit reached", r)
        self.assertEqual(run.call_count, 1)
        self.assertIn("90 sekunder", self.ask(rc=None)[0])

    def test_the_worker_waits_as_long_as_opencode_says(self):
        f = oc.Follower()
        f.convert(LIMIT)
        self.assertAlmostEqual(f.until, time.time() + 4011, delta=30)


if __name__ == "__main__":
    unittest.main()
