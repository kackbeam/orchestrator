"""How much the planner thinks: each provider gets its own value for the level, and the page shows what a model can do."""
import contextlib, io, json, os, re, shutil, subprocess, sys, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import orch_common as common
import orchestrator as o
import webview
from tests.test_gemini import SCHEMA, env, server

OK = '{"title": "M1"}'
BAD_LEVEL = (400, [{"error": {"code": 400, "message": "Thinking level HIGH is not supported for this model."}}])


class Levels(unittest.TestCase):
    def value(self, provider, model, want):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            return o.think_value(common.think_levels(provider, model), model, want), out.getvalue()

    def test_each_provider_gets_its_own_word(self):
        for provider, model, want, sent in (
                ("deepseek", "deepseek-flash", "max", "max"), ("deepseek", "deepseek-v4-pro", "off", "none"),
                ("claude", "opus", "max", "max"), ("gemini", "gemini-helium", "max", "xhigh"),
                ("gemini", "gemini-helium", "off", "minimal"), ("nvidia", "thinkingmachines/inkling-2-mini", "max", "max"),
                ("nvidia", "qwen/qwen4-35b-a3b", "off", {"chat_template_kwargs": {"enable_thinking": False}})):
            self.assertEqual(self.value(provider, model, want)[0], sent, (model, want))

    def test_a_missing_level_becomes_the_nearest_and_is_said(self):
        for provider, model, want, sent in (
                ("gemini", "gemini-3.8-flash", "max", "high"), ("gemini", "gemini-3.8-flash", "off", "low"),
                ("deepseek", "deepseek-flash", "medium", "high"), ("claude", "", "off", "low"),
                ("nvidia", "nvidia/nemotron-3.5-super-vl-120b-a12b", "max", "high")):
            got, log = self.value(provider, model, want)
            self.assertEqual(got, sent, (model, want))
            self.assertIn("har ikke niveauet", log)
        self.assertNotIn("har ikke", self.value("deepseek", "deepseek-flash", "max")[1])

    def test_nothing_is_sent_to_a_model_that_cannot_be_set_or_is_unknown(self):
        for m in ("stepfun-ai/step-5-preview", "moonshotai/kimi-k3.1-pro", "someone/new-model"):
            got, log = self.value("nvidia", m, "max")
            self.assertIsNone(got)
            self.assertIn("intet niveau", log)

    def test_local_models_as_ollama_reports_them(self):
        f = common.ollama_think_levels
        self.assertEqual(f({"thinking": {"values": [False, "off", "low", "high", "xhigh"], "default": "high"}}),
                         ({"off": False, "low": "low", "high": "high", "max": "xhigh"}, "high"))
        self.assertEqual(f({"thinking": {"values": ["low", "medium", "high", "xhigh"], "default": "xhigh"}})[1], "max")
        self.assertEqual(f({"thinking": {"values": [False, True], "default": True}}), ({"off": False, "on": True}, "on"))
        self.assertEqual(f({"thinking": {"values": [False], "default": False}}), ({}, ""))
        self.assertEqual(f({"capabilities": ["thinking"]}), ({"off": False, "on": True}, "on"))
        self.assertEqual(f({"capabilities": ["completion"]}), ({}, ""))
        self.assertEqual(common.pick_think({"off": False, "on": True}, "low"), "on")


class Calls(unittest.TestCase):
    def ask(self, cls, *answers, think="", **kv):
        """(result or error, the request bodies, the log)"""
        with server(*answers) as (url, seen), env(GEMINI_API_KEY="g-test", NVIDIA_API_KEY="n-test", ORCH_CLOUD_BASE_URL=url, **kv), \
                mock.patch.object(o, "planner_live_on", return_value=False), contextlib.redirect_stdout(io.StringIO()) as out:
            try:
                r = cls().call("s", "u", SCHEMA, think=think)
            except RuntimeError as e:
                r = e
        return r, [x[2] for x in seen], out.getvalue()

    def test_level_is_in_the_request_and_standard_sends_nothing(self):
        _, (body,), _ = self.ask(o.GeminiPlanner, OK, think="max")
        self.assertEqual(body["reasoning_effort"], "high")
        _, (body,), _ = self.ask(o.GeminiPlanner, OK)
        self.assertNotIn("reasoning_effort", body)
        _, (body,), _ = self.ask(o.NvidiaPlanner, OK, think="off", ORCH_NVIDIA_PLANNER_MODEL="qwen/qwen4-35b-a3b")
        self.assertEqual(body["chat_template_kwargs"], {"enable_thinking": False})
        self.assertNotIn("reasoning_effort", body)

    def test_a_refused_level_is_dropped_instead_of_stopping_the_run(self):
        r, bodies, log = self.ask(o.GeminiPlanner, BAD_LEVEL, OK, think="high")
        self.assertEqual(r["title"], "M1")
        self.assertEqual(["reasoning_effort" in b for b in bodies], [True, False])
        self.assertIn("afviste tænkeniveauet", log)

    def test_an_error_without_a_level_is_not_tried_again(self):
        r, bodies, _ = self.ask(o.GeminiPlanner, BAD_LEVEL)
        self.assertIsInstance(r, RuntimeError)
        self.assertEqual(len(bodies), 1)

    def deepseek(self, think, *answers):
        p = o.DeepSeekPlanner.__new__(o.DeepSeekPlanner)
        p.model, bodies = "deepseek-flash", []
        left = [{"choices": [{"message": {"content": c}, "finish_reason": f}], "usage": {}} for c, f in answers]
        with mock.patch.object(p, "_chat", side_effect=lambda b: bodies.append(dict(b)) or left.pop(0), create=True), \
                mock.patch.multiple(o, spend=mock.DEFAULT, ledger=mock.DEFAULT, say=mock.DEFAULT):
            self.assertEqual(p.call("s", "u", SCHEMA, think=think)["title"], "M1")
        return bodies

    def test_deepseek_max_has_room_for_the_plan(self):
        body, = self.deepseek("max", (OK, "stop"))
        self.assertEqual((body["reasoning_effort"], body["max_tokens"]), ("max", max(262144, o.DEEPSEEK_MAX_TOKENS)))
        body, = self.deepseek("", (OK, "stop"))
        self.assertEqual(("reasoning_effort" in body, body["max_tokens"]), (False, o.DEEPSEEK_MAX_TOKENS))

    def test_a_cut_off_plan_is_asked_for_again_one_level_lower(self):
        first, second = self.deepseek("max", ('{"tit', "length"), (OK, "stop"))
        self.assertEqual((first["reasoning_effort"], second["reasoning_effort"]), ("max", "high"))

    def test_a_cut_off_answer_without_a_level_steps_down_from_the_models_standard(self):
        # reviews send no level: the same answer was cut off three times in a row before this
        first, second = self.deepseek("", ('{"tit', "length"), (OK, "stop"))
        self.assertNotIn("reasoning_effort", first)
        self.assertEqual(second["reasoning_effort"], "low")   # DeepSeek's standard is high; it has no medium

    def test_a_cut_off_answer_at_the_lowest_level_goes_to_the_standard(self):
        first, second = self.deepseek("low", ('{"tit', "length"), (OK, "stop"))
        self.assertEqual((first["reasoning_effort"], "reasoning_effort" in second), ("low", False))

    def test_local_model(self):
        answer = {"message": {"content": OK}, "prompt_eval_count": 1, "eval_count": 1}
        levels = {"off": False, "high": "high", "max": "xhigh"}
        for think, sent in (("max", "xhigh"), ("off", False), ("", None)):
            with mock.patch.object(o, "ollama_chat", return_value=answer) as chat, mock.patch.object(o, "say"), \
                    mock.patch.object(o, "ollama_levels", return_value=levels):
                o.LocalPlanner().call("s", "u", SCHEMA, think=think)
            self.assertIs(chat.call_args.args[0].get("think"), sent) if sent is not None else self.assertNotIn("think", chat.call_args.args[0])

    def test_claude_code_gets_the_effort(self):
        result = json.dumps({"type": "result", "structured_output": {"title": "M1"}})
        for think, flag, limit in (("max", ["--effort", "max"], 1800), ("off", ["--effort", "low"], 600), ("", [], 600)):
            with mock.patch.object(o, "run_capped", return_value=(0, result, "")) as run, mock.patch.object(o, "say"), \
                    mock.patch.object(o.shutil, "which", return_value="claude"), mock.patch.object(o, "planner_live_on", return_value=False):
                p = o.ClaudePlanner.__new__(o.ClaudePlanner); p.model = "opus"
                self.assertEqual(p.call("s", "u", SCHEMA, think=think), {"title": "M1"})
            cmd, timeout = run.call_args.args[:2]
            i = cmd.index("--effort") if "--effort" in cmd else len(cmd)
            self.assertEqual((cmd[i:i + 2], timeout), (flag, limit))

    def test_only_the_milestone_plan_uses_the_setting(self):
        src = Path(o.__file__).read_text(encoding="utf-8")
        self.assertEqual(src.count('"think": PLANNER_EFFORT'), 1)
        for value, sent in (("max", {"think": "max"}), ("", {}), ("nonsense", {})):
            planner = mock.Mock(); planner.name = "x"
            planner.call.return_value = {"goal_complete": True, "tasks": []}
            st = mock.Mock(); st.data = {"milestones": []}
            with mock.patch.multiple(o, PLANNER_EFFORT=value, say=mock.DEFAULT, project_context=mock.Mock(return_value="")), \
                    mock.patch.object(o, "wishes_load", return_value=[]):
                self.assertIsNone(o.plan_milestone(st, planner))
            kw = planner.call.call_args.kwargs
            self.assertEqual({k: v for k, v in kw.items() if k == "think"}, sent)


class Page(unittest.TestCase):
    def test_setting_is_saved_and_reaches_the_run(self):
        self.assertEqual(webview.clean_settings({"planner_effort": "medium"}), ({"planner_effort": "medium"}, None))
        self.assertIsNotNone(webview.clean_settings({"planner_effort": "ultra"})[1])
        self.assertEqual(o.SETTINGS_ENV["planner_effort"], "ORCH_PLANNER_EFFORT")

    def test_every_offered_cloud_model_but_the_undocumented_has_levels(self):
        with mock.patch.object(webview, "_model_facts", side_effect=lambda m: {"think": {"levels": ["off"], "std": ""}} if m == "a" else {}):
            t = webview.think_options(["a", "b"], [])
        self.assertEqual(t["gemini-3.8-flash"], {"levels": ["low", "medium", "high"], "std": "medium"})
        self.assertIn("a", t); self.assertNotIn("b", t); self.assertIn("opus", t)
        missing = [m for ms in common.CLOUD_MODELS.values() for m in ms if m not in t]
        self.assertEqual(missing, [])

    @unittest.skipUnless(shutil.which("node"), "node mangler")
    def test_badge(self):
        src = Path(webview.__file__).read_text(encoding="utf-8")
        fns = src[src.index("const THINK = {"):src.index("function mMeta(")]
        data = {"options": {"think": {"m": {"levels": ["low", "max"], "std": "max"}, "loc:latest": {"levels": ["off", "on"], "std": ""},
                                      "fast": {"levels": [], "std": ""}}}}
        js = "const esc = x => x, mName = v => String(v).replace(/:latest$/, '');\n" + f"const setData = {json.dumps(data)};\n{fns}\n" + \
             "console.log(JSON.stringify([thinkTxt('m'), thinkTxt('loc'), thinkTxt('fast'), thinkTxt('new'), thinkTip('m')," \
             "mThink('local_model', 'loc'), mThink('test_review_local_model', 'loc')]));"
        r = subprocess.run(["node", "-"], input=js, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        a = json.loads(r.stdout)
        self.assertEqual(a[:4], ["💭 lav · maks", "💭 fra · til", "💭 ingen niveauer", ""])
        self.assertIn("standard: maks", a[4])
        self.assertIn("fra · til", a[5]); self.assertEqual(a[6], "")


if __name__ == "__main__":
    unittest.main()
