"""🔎 Find årsagen: Claude reads (and only reads) the project, and the user reads the message before it is sent. And the planner's tip,
which no longer says "on track" when the same part of the test has failed three times in a row."""
import json, os, re, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check, find_cause, orchestrator as o, webview, worker_check as wc

ANSWER = {"found": True, "cause": "Testspillet  er\nforkert", "evidence": ["rom.py:12 tæller aldrig op"], "confidence": "høj", "worker_message": "Ret rom.py linje 12"}
RUN = """RECEIVER FAILED: bestaaet {n}/12; mislykkedes: ['x{n}']
  [OK] frames stiger frames_delta={n}
  [FAIL] billedet aendrer sig > 10 % efter tryk input_diff=0.0000% frames={n}->767
"""


class Project(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / "demo" / ".orch"
        self.logs = self.dir / "logs"
        self.logs.mkdir(parents=True)
        self.task = {"id": "M1.T2", "title": "Spil", "prompt": "Bevis spillet", "done_when": "Det virker", "test": "python t.py", "files": ["t.py"],
                     "attempts": 1, "status": "pending", "in_progress": True, "started_at": time.time() - 600}
        self.st = SimpleNamespace(dir=self.dir, logs=self.logs, proj=self.dir.parent, data={"milestones": [{"tasks": [self.task]}]})
        self.patch(o, "say", mock.Mock())

    def patch(self, target, name, new):
        p = mock.patch.object(target, name, new)
        p.start()
        self.addCleanup(p.stop)
        return new

    def run_file(self, i, text, kind="bridge", age=None):
        f = self.logs / f"M1.T2-1.{kind}{i if kind == 'bridge' else ''}.txt"
        f.write_text(text, encoding="utf-8")
        t = time.time() - (age if age is not None else 300 - i * 10)
        os.utime(f, (t, t))


class SameFailure(Project):
    def test_the_same_part_with_other_numbers_counts(self):
        for i in range(1, 5):
            self.run_file(i, RUN.format(n=700 + i))
        line, times = wc.same_failure(self.logs, self.task)
        self.assertEqual(times, 4)
        self.assertIn("efter tryk", line)

    def test_a_pass_or_another_failure_begins_again(self):
        self.run_file(1, RUN.format(n=1))
        self.run_file(2, "alt bestod\n")
        self.run_file(3, RUN.format(n=3))
        self.assertEqual(wc.same_failure(self.logs, self.task)[1], 1)
        self.run_file(4, "KeyError: 'knap'\n")
        self.assertEqual(wc.same_failure(self.logs, self.task), ("KeyError: 'knap'", 1))

    def test_words_every_failed_run_has_say_nothing(self):
        for i, name in enumerate(("test_a", "test_b", "test_c"), 1):
            self.run_file(i, f"FAIL: {name} (x.{name})\nAssertionError: {i} != 0\nRan 3 tests in 0.{i}s\nFAILED (failures=1)\nBUILD FAILED in {i}s\n")
        self.assertEqual(wc.same_failure(self.logs, self.task)[1], 1)

    def test_a_heading_or_a_passed_check_is_not_the_same_part(self):
        for i, name in enumerate(("lyd", "billede", "knap"), 1):
            self.run_file(i, f"DEMO FAILED: {i} af 12\n[OK] viser en error ved forkert fil\n[FAIL] {name} virker\n")
        self.assertEqual(wc.same_failure(self.logs, self.task), ("[FAIL] knap virker", 1))

    def test_only_this_task_since_it_was_started(self):
        for i in range(1, 4):
            self.run_file(i, RUN.format(n=i), age=5000 - i)
        (self.logs / "M1.T21-1.bridge1.txt").write_text(RUN.format(n=1), encoding="utf-8")
        self.assertEqual(wc.same_failure(self.logs, self.task), ("", 0))


class Tip(Project):
    def ask(self, runs, **answer):
        for i in range(1, runs + 1):
            self.run_file(i, RUN.format(n=i))
        with mock.patch.multiple(o, DeepSeekPlanner=mock.Mock(), pcall=mock.Mock(return_value={"tip": "t", "why": "w", "worker_message": "Gæt", **answer})), \
                mock.patch.object(webview, "running_task", return_value="M1.T2"), \
                mock.patch.dict(os.environ, {"ORCH_TIP_ID": webview.planner_tip_working(self.dir, "", "M1.T2")}):
            o.cmd_tip(self.st, "deepseek", "")
            self.prompt = o.pcall.call_args.args[3]
        t = webview.planner_tip_state(self.dir)
        return t["verdict"], t["kept"], [x["text"] for x in webview.read_json(self.dir / "TIPS.json") or []]

    def test_on_track_is_overruled_after_three(self):
        self.assertEqual(self.ask(2, verdict="on_track"), ("on_track", "on_track", []))
        self.assertEqual(self.ask(3, verdict="on_track"), ("stuck", "stuck", []))
        self.assertIn("Den samme del af testen er fejlet 3 gange i træk: [FAIL] billedet", self.prompt)

    def test_a_guess_is_not_sent_but_a_real_tip_is(self):
        self.assertEqual(self.ask(3, verdict="stuck"), ("stuck", "stuck", []))
        self.assertEqual(self.ask(3, verdict="off_course"), ("off_course", "", ["Gæt"]))


class ReadOnly(unittest.TestCase):
    def cmd(self, **kw):
        with mock.patch.object(o.shutil, "which", return_value="claude"), mock.patch.object(o, "planner_live_on", return_value=False), \
                mock.patch.object(o, "run_capped", return_value=(0, '{"type": "result", "structured_output": {"a": 1}}', "")) as run:
            o.claude_cli_call("s", "u", {}, **kw)
        return run.call_args.args[0], run.call_args.kwargs["cwd"]

    def test_it_can_read_and_nothing_else(self):
        cmd, cwd = self.cmd(read_in=Path("C:/p"))
        self.assertEqual((cmd[cmd.index("--tools") + 1], cmd[cmd.index("--permission-mode") + 1], Path(cwd)), ("Read,Glob,Grep", "dontAsk", Path("C:/p")))
        self.assertIn("--restricted", cmd)
        self.assertIn("--strict-mcp-config", cmd)
        self.assertNotIn("--allowedTools", cmd)
        self.assertIn("Read(**/.env*)", cmd[cmd.index("--disallowedTools") + 1])

    def test_the_steps_are_heard_and_stop_ends_claude(self):
        """With a real program in Claude's place, and without a live file (as the page's command runs)."""
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "fake.py"
            fake.write_text("import json, sys, time\nsys.stdin.read()\nprint(json.dumps({'type': 'assistant', 'n': 1}), flush=True)\ntime.sleep(30)\n", encoding="utf-8")
            heard, real, t0 = [], o.run_capped, time.time()
            with mock.patch.object(o.shutil, "which", return_value="claude"), mock.patch.object(o, "PLANNER_LIVE_DIR", None), \
                    mock.patch.object(o, "run_capped", lambda cmd, *a, **kw: real([sys.executable, str(fake)], *a, **kw)):
                with self.assertRaises(RuntimeError):
                    o.ClaudeReader(tmp, heard.append, lambda: bool(heard)).call("s", "u", {})
        self.assertEqual(heard, [{"type": "assistant", "n": 1}])
        self.assertLess(time.time() - t0, 15)

    def test_the_other_questions_still_have_no_tools(self):
        cmd, cwd = self.cmd()
        self.assertEqual(cmd[cmd.index("--tools") + 1], "")
        self.assertNotIn("--restricted", cmd)
        self.assertNotEqual(Path(cwd), Path("C:/p"))


class Asked(Project):
    """A project whose task M1.T2 runs, with a Claude that answers from here."""
    def setUp(self):
        super().setUp()
        self.ask = self.patch(webview, "ask_planner", mock.Mock())
        self.running = self.patch(webview, "running_task", mock.Mock(return_value="M1.T2"))

    def post(self, **body):
        return webview.find_cause_post(self.dir, body)

    def state(self):
        return webview.planner_tip_state(self.dir, "CAUSE.json")

    def answer(self, answer=ANSWER, during=lambda: None, **settings):
        def call(reader, *a, **k):
            reader.on_event({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read", "input": {"file_path": str(self.dir.parent / "tools" / "rom.py")}}]}})
            self.step = self.state()
            during()
            if isinstance(answer, Exception):
                raise answer
            return answer
        with mock.patch.object(o.ClaudeReader, "call", call), mock.patch.object(o, "SETTINGS", settings), \
                mock.patch.dict(os.environ, {"ORCH_TIP_ID": self.state()["id"]}):
            o.cmd_find_cause(self.st, "local")


class FindCause(Asked):
    def test_from_the_button_to_the_worker(self):
        self.assertIsNone(self.post(question="hvorfor?"))
        self.assertEqual(self.ask.call_args.args, (self.dir, "--find-cause"))
        self.assertIn("allerede", self.post())
        self.answer()
        self.assertEqual((self.step["status"], self.step["step"], self.step["steps"]), ("working", "Læser tools/rom.py", 1))
        c = self.state()
        self.assertEqual((c["status"], c["found"], c["cause"], c["task"]), ("done", True, "Testspillet er forkert", "M1.T2"))
        self.assertFalse((self.dir / "TIPS.json").exists())                # nothing is sent before the user has read it
        self.assertIn("skiftet", self.post(send="x", id="en anden"))
        self.assertEqual(self.post(send=" "), "tom besked")
        self.assertIsNone(self.post(send="Ret  linje 12 nu", id=c["id"]))
        tip = webview.read_json(self.dir / "TIPS.json")[0]
        self.assertEqual((tip["text"], tip["task"], tip.get("by")), ("Ret linje 12 nu", "M1.T2", None))
        self.assertIn("allerede sendt", self.post(send="igen", id=c["id"]))
        self.assertEqual((self.state()["sent"], self.state()["worker_message"]), (True, "Ret linje 12 nu"))

    def test_not_to_another_task(self):
        self.post()
        self.answer()
        self.running.return_value = "M1.T3"
        self.assertIn("ikke længere", self.post(send="x", id=self.state()["id"]))
        self.assertFalse((self.dir / "TIPS.json").exists())

    def test_only_while_a_task_runs(self):
        self.running.return_value = None
        self.assertIn("ingen opgave", self.post())
        self.ask.assert_not_called()

    def test_a_stopped_search_leaves_nothing(self):
        self.post()
        self.answer(during=lambda: self.post(stop=True))
        self.assertIsNone(self.state())

    def test_the_reason_is_told_when_it_fails(self):
        self.post()
        self.answer(RuntimeError("grænsen er nået"))
        self.assertEqual((self.state()["status"], self.state()["error"]), ("error", "grænsen er nået"))
        self.assertIsNone(self.post())      # and it can be tried again

    def test_a_project_that_stays_on_the_machine_is_not_sent_away(self):
        self.post()
        self.answer(cloud="off")
        self.assertEqual(self.state()["status"], "error")
        self.assertIn("på pc'en", self.state()["error"])

    def test_claude_gets_every_run_and_what_repeats(self):
        for i in range(1, 4):
            self.run_file(i, RUN.format(n=i))
        p = find_cause.make_prompt(self.logs, self.task, [{"id": "a", "text": "Brug broen", "task": "M1.T2"}], "DIFF", "REGLER", "hvorfor?")
        for x in ("bridge1.txt", "bridge2.txt", "bridge3.txt", "FEJLET 3 GANGE", "Brug broen", "DIFF", "REGLER", "hvorfor?", "- t.py".strip("- ")):
            self.assertIn(x, p)

    def test_a_cause_without_evidence_is_not_found(self):
        self.assertFalse(find_cause.clean({**ANSWER, "evidence": []})["found"])
        self.assertEqual(find_cause.clean({**ANSWER, "confidence": "helt vildt"})["confidence"], "lav")
        for bad in (None, {}, {**ANSWER, "cause": " "}):
            with self.assertRaises(RuntimeError):
                find_cause.clean(bad)


class ByItself(Asked):
    """After three equal failures the run asks Claude without the user."""
    def setUp(self):
        super().setUp()
        self.task["base"] = "abc"
        self.patch(o.shutil, "which", mock.Mock(return_value="claude"))
        self.patch(o, "work_diff", mock.Mock(return_value=""))
        self.told = self.patch(o, "notify", mock.Mock())
        self.patch(o, "SPENT_FILE", None)
        self.patch(o, "ACTIVE_PLANNER", SimpleNamespace(name="deepseek"))
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("ORCH_AUTO_CAUSE", None)

    def fail(self, *numbers):
        for i in numbers:
            self.run_file(i, RUN.format(n=i))
        o.auto_find_cause(self.st, self.task)
        return self.ask.call_count

    def sent(self):
        return [(t["text"], t["task"], t.get("by")) for t in webview.read_json(self.dir / "TIPS.json") or []]

    def test_the_third_equal_failure_starts_it_once(self):
        self.assertEqual([self.fail(1), self.fail(2), self.fail(3)], [0, 0, 1])
        self.assertEqual((self.state()["auto"], self.state()["task"]), (3, "M1.T2"))
        self.answer()
        self.assertEqual(self.fail(4, 5, 6, 7), 1)                 # once per attempt
        self.task["attempts"] = 2
        self.assertEqual(self.fail(8), 1)                          # and the runs before the answer do not count again
        for i in (11, 12, 13):
            self.run_file(i, RUN.format(n=i), age=-i)
        self.assertEqual(self.fail(), 2)

    def other(self, part, *numbers):
        for i in numbers:
            self.run_file(i, f"E2E OK\n{part} FAILED - se findings/{part}.txt\n", age=-i)
        o.auto_find_cause(self.st, self.task)
        return self.ask.call_count

    def test_another_part_that_gets_stuck_starts_it_again(self):
        self.assertEqual(self.fail(1, 2, 3), 1)
        self.answer()
        self.assertEqual([self.other("LIBRARY", 11), self.other("LIBRARY", 12), self.other("LIBRARY", 13)], [1, 1, 2])
        self.answer()
        self.assertEqual(self.other("LIBRARY", 21, 22, 23), 2)     # the same part again: once per attempt
        self.task["attempts"] = 2
        self.assertEqual(self.other("LIBRARY", 31, 32, 33), 3)

    def test_at_most_three_searches_in_an_attempt(self):
        counts = []
        for k, part in enumerate(("LYD", "BILLEDE", "KNAP", "MENU"), 1):
            counts.append(self.other(part, *range(10 * k, 10 * k + 3)))
            self.answer()
        self.assertEqual(counts, [1, 2, 3, 3])

    def test_the_searched_parts_survive_the_plan_file(self):
        self.fail(1, 2, 3)
        self.task["_cause"] = json.loads(json.dumps(self.task["_cause"]))
        self.answer()
        self.assertEqual(self.fail(4, 5, 6), 1)
        self.task["_cause"] = [1]                                  # from before the parts were kept
        self.task["attempts"] = 1
        self.assertEqual(self.other("LIBRARY", 11, 12, 13), 1)

    def test_when_it_does_not_start(self):
        for name, change in {"off": lambda: os.environ.update(ORCH_AUTO_CAUSE="0"), "model test": lambda: self.task.pop("base"),
                             "no claude": lambda: setattr(o.shutil.which, "return_value", None)}.items():
            with self.subTest(name), mock.patch.dict(os.environ), mock.patch.dict(self.task):
                change()
                self.assertEqual(self.fail(1, 2, 3), 0)
            o.shutil.which.return_value = "claude"
        with mock.patch.object(o, "ACTIVE_PLANNER", SimpleNamespace(name="local")), mock.patch.object(o, "CLOUD", False):
            self.assertEqual(self.fail(1, 2, 3), 0)                # nothing of the project leaves the machine
        with mock.patch.object(webview, "find_cause_post", side_effect=OSError("x")):
            self.fail(1, 2, 3)                                     # never stops the run
        self.assertEqual(self.fail(1, 2, 3), 1)

    def test_a_stopped_search_does_not_start_again(self):
        self.fail(1, 2, 3)
        self.post(stop=True)
        self.assertEqual(self.fail(4), 1)

    def test_a_sure_answer_goes_to_the_worker_as_advice(self):
        self.fail(1, 2, 3)
        self.answer()
        self.assertEqual(self.sent(), [("Ret rom.py linje 12", "M1.T2", "claude")])
        self.assertTrue(self.state()["sent"])
        self.told.assert_not_called()
        with mock.patch.multiple(o, TIPS_FILE=self.dir / "TIPS.json", CURRENT_TASK=self.task, ATTEMPT_TIPS=set(), TIP_SHOWN={}, LOOP_FINAL=None):
            text = o.live_tip()
            self.assertIn("TIP FRA CLAUDE", text)
            self.assertIn("så længe det ikke strider mod opgaven", text)
            self.assertNotIn("FRA BRUGEREN", text)
            self.assertEqual(o.user_messages(self.task), "")       # and the reviews do not take it for the user's wish

    def test_an_unsure_answer_is_only_told(self):
        for answer, words in (({**ANSWER, "confidence": "middel"}, "ikke sikker"), ({**ANSWER, "found": False}, "ikke fundet")):
            (self.dir / "CAUSE.json").unlink(missing_ok=True)
            self.task.pop("_cause", None)
            self.told.reset_mock()
            self.fail(1, 2, 3)
            self.answer(answer)
            self.assertEqual((self.sent(), self.state()["kept"]), ([], "unsure"))
            self.assertIn(words, self.told.call_args.args[0])
        self.assertIsNone(self.post(send="Ret den", id=self.state()["id"]))      # the user can still send it
        self.assertEqual(self.sent(), [("Ret den", "M1.T2", None)])

    def test_not_sent_when_the_test_has_passed_or_the_task_is_over(self):
        self.fail(1, 2, 3)
        self.answer(during=lambda: self.run_file(4, "alt bestod"))
        self.assertEqual((self.sent(), self.state()["kept"]), ([], "changed"))
        (self.logs / "M1.T2-1.bridge4.txt").unlink()
        (self.dir / "CAUSE.json").unlink()
        self.task.pop("_cause")
        self.fail(1, 2, 3)
        self.answer(during=lambda: setattr(self.running, "return_value", "M1.T3"))
        self.assertEqual((self.sent(), self.state()["kept"]), ([], "changed"))
        self.told.assert_not_called()

    def test_the_page_cannot_ask_as_the_run(self):
        self.assertIn('if k != "auto"', Path(webview.__file__).read_text(encoding="utf-8"))
        self.post()
        self.answer()
        self.assertEqual((self.sent(), "auto" in self.state()), ([], False))

    def test_the_switch(self):
        self.assertTrue(webview.switch_on(self.dir, "auto_cause", "ORCH_AUTO_CAUSE"))
        self.assertEqual(webview.clean_settings({"auto_cause": "0"}), ({"auto_cause": "0"}, None))
        (self.dir / "settings.json").write_text('{"auto_cause": "0"}', encoding="utf-8")
        self.assertFalse(webview.switch_on(self.dir, "auto_cause", "ORCH_AUTO_CAUSE"))
        self.assertEqual(o.SETTINGS_ENV["auto_cause"], "ORCH_AUTO_CAUSE")


class Sheet(unittest.TestCase):
    def show(self, cause, tip=None, running=True):
        page = check.page_script(Path(webview.__file__).read_text(encoding="utf-8"))
        code = re.search(r"^const ptipTask = .*?^}\n", page, re.S | re.M)[0] + re.search(r"^let causeWas = .*?^function causeRender.*?^}\n", page, re.S | re.M)[0]
        esc = re.search(r"^function esc\(.*$", page, re.M)[0]
        s = {"running": running, "planner_tip": tip, "cause": cause, "milestone": {"tasks": [{"id": "M1.T2", "status": "pending", "started": 1}]}}
        js = f"""const els = {{}}; const $ = q => els[q] = els[q] || {{dataset: {{}}}}; {esc} const hhmm = () => "10:00"; const toast = () => {{}};
            const cnt = (n, a, b) => n + " " + a; const curTask = s => s.milestone.tasks[0]; {code}
            ptipRender({json.dumps(s)}); causeRender({json.dumps(s)}); console.log(JSON.stringify(els));"""
        r = subprocess.run(["node", "-"], input=js, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_the_answer_can_be_edited_and_sent(self):
        evil = "<img src=x onerror=1></textarea>"
        base = {"id": "a", "task": "M1.T2", "status": "done", "found": True, "cause": evil, "evidence": [evil], "confidence": "høj", "worker_message": evil}
        h = self.show(base)["#cause"]["innerHTML"]
        self.assertNotIn("<img", h)
        for x in ("Sandsynlig årsag", 'id="causet"', 'id="causes"', "ikke kørt noget"):
            self.assertIn(x, h)
        self.assertNotIn("causes", self.show({**base, "sent": True})["#cause"]["innerHTML"])
        auto = {**base, "auto": 3, "tokens": 84000}
        self.assertIn("af sig selv som et råd", self.show({**auto, "sent": True, "delivered": True})["#cause"]["innerHTML"])
        self.assertIn("84.000 tokens", self.show({**auto, "kept": "unsure"})["#cause"]["innerHTML"])
        self.assertIn('id="causes"', self.show({**auto, "kept": "unsure"})["#cause"]["innerHTML"])
        self.assertIn("ikke længere", self.show({**auto, "kept": "changed"})["#cause"]["innerHTML"])
        self.assertIn("ikke fundet", self.show({**base, "found": False})["#cause"]["innerHTML"])
        self.assertEqual(self.show({**base, "task": "M1.T1"})["#cause"].get("innerHTML") or "", "")      # an old answer to another task

    def test_the_button(self):
        self.assertFalse(self.show(None)["#causebox"]["hidden"])
        self.assertTrue(self.show(None, running=False)["#causebox"]["hidden"])
        e = self.show(None, {"status": "done", "tip": "t", "verdict": "stuck", "kept": "stuck"})
        self.assertIn("Sidder fast", e["#ptip"]["innerHTML"])
        self.assertNotIn("ptipsend", e["#ptip"]["innerHTML"])
        self.assertIn("pri", e["#causeb"]["className"])
        e = self.show({"id": "a", "task": "M1.T2", "status": "working", "waited": 75, "step": "Læser a.py", "steps": 3})
        self.assertIn("1 min 15 s", e["#cause"]["innerHTML"])
        self.assertTrue(e["#causeb"]["hidden"])


if __name__ == "__main__":
    unittest.main()
