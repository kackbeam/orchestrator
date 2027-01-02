"""Antigravity (agy) as the worker for every task (worker = antigravity).

No Antigravity call and no network: the agy run is replaced by a small Python stub that prints the same
stream-json events agy prints, so our own handling is what gets checked.
Run: python -m unittest tests.test_antigravity_worker
"""
import json
import os
import re
import sys
import tempfile
import textwrap
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import orchestrator as o  # noqa: E402
import webview  # noqa: E402

STUB_OK = textwrap.dedent("""
    import json, sys
    print(json.dumps({"event": "init", "conversation_id": "c1"}), flush=True)
    print(json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "state": "ACTIVE",
        "step_index": 2, "tool_name": "run_command", "tool_info": {"parameters": {"CommandLine": "pytest -q"}}}}), flush=True)
    print(json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "state": "DONE",
        "step_index": 2, "tool_name": "run_command", "tool_info": {"output": "ok"}}}), flush=True)
    print(json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "state": "ACTIVE",
        "text_delta": "Rettede filen."}}), flush=True)
    print(json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "Færdig.",
        "usage": {"input_tokens": 100, "output_tokens": 20}}}), flush=True)
""")

STUB_SILENT_ERROR = textwrap.dedent("""
    import json
    print(json.dumps({"event": "result", "result": {"status": "ERROR", "response": "",
        "error": "quota exhausted"}}), flush=True)
""")


class AgyEvents(unittest.TestCase):
    def test_text_tool_result_and_error_lines(self):
        text = json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "hej"}})
        self.assertEqual(o.agy_event(text), ("text", "hej"))
        tool = json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "state": "ACTIVE",
                           "tool_name": "view_file", "tool_info": {"parameters": {"AbsolutePath": "a.py"}}}})
        kind, data = o.agy_event(tool)
        self.assertEqual((kind, data["name"], data["state"]), ("tool", "view_file", "ACTIVE"))
        self.assertEqual(o.agy_event(json.dumps({"event": "result", "result": {"response": "x"}})), ("result", {"response": "x"}))
        self.assertEqual(o.agy_event(json.dumps({"event": "error", "error": "boom"})), ("error", "boom"))

    def test_unknown_or_broken_lines_are_ignored(self):
        self.assertEqual(o.agy_event("not json"), (None, None))
        self.assertEqual(o.agy_event(json.dumps({"event": "init", "conversation_id": "c"})), (None, None))


class AgyCommand(unittest.TestCase):
    def test_prompt_goes_in_a_file_not_on_the_command_line(self):
        cmd = o.agy_command(Path("C:/p/.orch/logs/M1.T1-1.prompt.txt"), "Gemini 3.8 Flash (Medium)", "C:/proj")
        self.assertIn("--dangerously-skip-permissions", cmd)
        self.assertEqual(cmd[cmd.index("--model") + 1], "Gemini 3.8 Flash (Medium)")
        self.assertEqual(cmd[cmd.index("--output-format") + 1], "stream-json")
        self.assertIn("M1.T1-1.prompt.txt", cmd[-1])
        self.assertLess(len(" ".join(cmd)), 2000)

    def test_model_is_set_by_env_with_a_default(self):
        with mock.patch.dict(os.environ, {"ORCH_AGY_MODEL": ""}):
            self.assertEqual(o.agy_worker_model(), o.AGY_DEFAULT_MODEL)
        with mock.patch.dict(os.environ, {"ORCH_AGY_MODEL": "Claude Sonnet"}):
            self.assertEqual(o.agy_worker_label(), "antigravity Claude Sonnet")


class AgyChoice(unittest.TestCase):
    def test_settings_accept_antigravity_as_worker(self):
        s, err = webview.clean_settings({"worker": "antigravity"})
        self.assertIsNone(err)
        self.assertEqual(s, {"worker": "antigravity"})

    def test_the_model_can_be_chosen_from_the_list(self):
        """The worker picker offers the models of orch_common.AGY_MODELS; the choice reaches agy as ORCH_AGY_MODEL."""
        s, err = webview.clean_settings({"worker": "antigravity", "agy_model": "Gemini Neon (Medium)"})
        self.assertIsNone(err)
        self.assertEqual(s["agy_model"], "Gemini Neon (Medium)")
        self.assertIsNotNone(webview.clean_settings({"agy_model": "Gemini Made Up (Medium)"})[1])
        self.assertEqual(o.SETTINGS_ENV["agy_model"], "ORCH_AGY_MODEL")
        self.assertIn("agy_model", webview.WORKER_KEYS)   # a new choice shows as the next worker, and the run restarts with it
        names = [m for m, _ in webview.AGY_MODELS]
        self.assertEqual(names[0], o.AGY_DEFAULT_MODEL)
        self.assertFalse([m for m in names if "Claude" in m])   # its quota is too small for a worker

    def test_the_picker_lists_every_model(self):
        src = (ROOT / "webview.py").read_text(encoding="utf-8")
        self.assertIn('"agy_models": AGY_MODELS', src)
        self.assertIn('add("◆ " + m, {worker: "antigravity", agy_model:', src)
        self.assertIn('"agy-gemini-helium"', src)   # the old favourite id of the default model still matches

    def test_worker_model_name_and_task_size(self):
        with mock.patch.object(o, "WORKER", "antigravity"), mock.patch.dict(os.environ, {"ORCH_AGY_MODEL": ""}):
            self.assertEqual(o.worker_model_name(), "antigravity " + o.AGY_DEFAULT_MODEL)
            self.assertEqual(o.task_size(), o.TASK_SIZE["antigravity"])


def _step(**su):
    return json.dumps({"event": "step_update", "step_update": su}) + "\n"


STEPS_RUN = [
    _step(step_type="agent_response", state="DONE", step_index=1, duration_seconds=2.0,
          usage={"input_tokens": 900, "output_tokens": 40, "thinking_tokens": 12}),
    _step(step_type="tool", state="ACTIVE", step_index=2, tool_name="update_steps",
          tool_info={"parameters": {"steps": [{"status": "done", "title": "Læs filen"},
                                              {"status": "in_progress", "title": "Ret fejlen i app.py"}]}}),
    _step(step_type="tool", state="DONE", step_index=2, tool_name="update_steps", tool_info={"output": "OK"}),
    _step(step_type="agent_response", state="ACTIVE", step_index=3, text_delta="Jeg retter "),
    _step(step_type="agent_response", state="DONE", step_index=3, text_delta="app.py.\n", duration_seconds=3.0,
          usage={"output_tokens": 30}),
    _step(step_type="tool", state="ACTIVE", step_index=4, tool_name="edit_file",
          tool_info={"parameters": {"Path": "C:\\p\\app.py"}}),
    _step(step_type="tool", state="ACTIVE", step_index=5, tool_name="run_command",
          tool_info={"parameters": {"CommandLine": "pytest -q"}}),
    _step(step_type="tool", state="ERROR", step_index=5, tool_name="run_command",
          tool_info={"error": {"type": "TOOL_ERROR", "message": "missing property 'WaitMsBeforeAsync'"}}),
    _step(step_type="agent_response", state="ACTIVE", step_index=6, text_delta="Færdig."),
    json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "Færdig."}}) + "\n",
]


class AgyLiveFile(unittest.TestCase):
    """agy's steps written in the proxy's live format, read back by the page's own parser."""

    def live(self):
        a = o.AgyLive("Gemini X")
        return "Live: M1.T1 forsøg 1\n" + "".join(a.feed(x) for x in STEPS_RUN) + a.finish()

    def test_each_model_step_gets_a_header_and_an_end_line(self):
        t = self.live()
        self.assertEqual(len(re.findall(r"^===== modelkald #\d+ kl\. [\d:]+ \(◆ Gemini X\) =====$", t, re.M)), 3)
        self.assertEqual(len(re.findall(r"^===== slut: ", t, re.M)), 2)   # the last step is cut off by the result
        self.assertIn("40 tokens, heraf 12 tænke-tokens", t)

    def test_tools_come_before_the_end_line_as_the_proxy_writes_them(self):
        t = self.live()
        call2 = t.split("===== modelkald #2")[1].split("===== modelkald #3")[0]
        self.assertLess(call2.index("--- skriver ---"), call2.index("Jeg retter app.py."))
        self.assertLess(call2.index("Jeg retter app.py."), call2.index("--- værktøjskald ---"))
        self.assertLess(call2.index('[edit] {"file_path": "C:\\\\p\\\\app.py"}'), call2.index("===== slut"))
        self.assertIn('[pwsh] {"command": "pytest -q"}', call2)
        self.assertIn("⚠ pwsh fejlede: missing property 'WaitMsBeforeAsync'", call2)

    def test_the_todo_tab_reads_the_step_list_and_the_calls(self):
        p = Path(tempfile.mkdtemp()) / "M1.T1-1.live.txt"
        p.write_text(self.live(), encoding="utf-8")
        d = webview.live_todo(p)
        self.assertEqual(d["calls"], 3)
        self.assertEqual(d["tools"], 3)
        self.assertEqual(d["todos"], [{"t": "Læs filen", "s": "completed"}, {"t": "Ret fejlen i app.py", "s": "in_progress"}])
        self.assertEqual(d["todos_call"], 1)

    def test_a_subagent_is_shown_by_its_role(self):
        line = o.AgyLive.tool_line("invoke_subagent", {"subagents": [{"role": "Docs Reader", "initial_prompt": "Læs docs/"}]})
        self.assertEqual(json.loads(line.split(" ", 1)[1]), {"description": "Docs Reader", "prompt": "Læs docs/"})
        self.assertTrue(line.startswith("[task] "))

    def test_broken_lines_write_nothing(self):
        a = o.AgyLive("m")
        self.assertEqual(a.feed("not json\n") + a.feed("[1, 2]\n") + a.feed('{"type": "status"}\n'), "")


class AgyRun(unittest.TestCase):
    def run_stub(self, script):
        tmp = Path(tempfile.mkdtemp())
        stub = tmp / "agy_stub.py"
        stub.write_text(script, encoding="utf-8")
        st = types.SimpleNamespace(proj=tmp)

        def log(ext):
            return tmp / f"M1.T1-0{ext}"
        task = {"id": "M1.T1", "attempts": 1}
        env = {"ORCH_WORKER_TIMEOUT_MIN": "5"}
        with mock.patch.object(o, "agy_command", lambda pf, m, p: [sys.executable, str(stub)]), \
             mock.patch.object(o.shutil, "which", return_value=sys.executable), \
             mock.patch.object(o, "check_long_task"), mock.patch.object(o, "say"), \
             mock.patch.dict(os.environ, env):
            reply = o.run_agy_worker(st, task, "Opgave: ret fil", log)
        return reply, task, log

    def test_reply_and_live_text_come_from_the_stream(self):
        reply, task, log = self.run_stub(STUB_OK)
        self.assertEqual(reply, "Færdig.")
        live = log(".live.txt").read_text(encoding="utf-8")
        self.assertIn("Rettede filen.", live)
        self.assertIn('[pwsh] {"command": "pytest -q"}', live)
        self.assertIn("===== modelkald #1", live)
        self.assertEqual(log(".out.txt").read_text(encoding="utf-8"), "Færdig.")
        self.assertNotIn("_stop_note", task)

    def test_a_failed_run_says_so_and_keeps_the_reason(self):
        reply, _, _ = self.run_stub(STUB_SILENT_ERROR)
        self.assertIn("intet svar fra Antigravity-worker", reply)
        self.assertIn("quota exhausted", reply)


if __name__ == "__main__":
    unittest.main()
