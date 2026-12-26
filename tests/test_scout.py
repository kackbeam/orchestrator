"""Before a big task the orchestrator itself sends out a helper that finds the places the worker needs."""

import json, os, subprocess, sys, threading, time, unittest, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import liveproxy, scout, webview
import orchestrator as o

ANSWER = "STEDER AT RETTE: src/big.py:10-20, funktionen load\n" + "x" * 100


class Scout(unittest.TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir, self.said, self.final, self.runs = Path(d.name), [], {}, []
        self.st = SimpleNamespace(proj=self.dir, logs=self.dir / "logs")
        self.st.logs.mkdir()
        (self.dir / "big.py").write_text("a\n" * (scout.MIN_KB * 1024), encoding="utf-8")
        self.task = {"id": "M1.T1", "title": "Ret {x}", "prompt": "Ret load i big.py", "files": ["big.py", "new.py"],
                     "done_when": "ok", "test": "python t.py", "base": "abcdef1234567", "attempts": 1}
        self.got = {"answer": ANSWER, "tok_in": 5, "tok_cache": 7, "tok_out": 2}
        self.live = liveproxy.LiveProxy("http://127.0.0.1:1")
        self.addCleanup(self.live.close)
        for target, k, v in ((o, "say", lambda *a: self.said.append(a[0])), (o, "LIVE", self.live), (o, "WORKER", "dsh"), (o, "is_cloud", lambda t: True),
                             (scout, "on", lambda: True), (scout, "run", self.fake_run)):
            p = mock.patch.object(target, k, v)
            p.start()
            self.addCleanup(p.stop)

    def fake_run(self, cmd, prompt, cwd, err_path, kill):
        self.runs.append(prompt)
        if isinstance(self.got, Exception):
            raise self.got
        return self.got

    def go(self):
        return o.scout_report(self.st, self.task, ["dsh"], self.final)

    def test_a_big_task_gets_a_report(self):
        text = self.go()
        self.assertIn("src/big.py:10-20", text)
        self.assertIn("OVERSIGT FRA EN HJÆLPER", text)
        self.assertIn("Ret load i big.py", self.runs[0])
        self.assertEqual(self.final, {"tok_in": 5, "tok_cache": 7, "tok_out": 2})

    def test_not_for_other_tasks(self):
        for change in ({"files": ["new.py"]}, {"files": []}, {"base": ""}, {"attempts": 2}):
            with self.subTest(change), mock.patch.dict(self.task, change):
                self.assertEqual(self.go(), "")
        for target, k, v in ((scout, "on", lambda: False), (o, "LIVE", None), (o, "WORKER", "claude")):
            with self.subTest(k), mock.patch.object(target, k, v):
                self.assertEqual(self.go(), "")
        self.assertEqual(self.runs, [])

    def test_off_unless_turned_on(self):
        code = "import scout; print(scout.on())"
        for value, on in ((None, "False"), ("0", "False"), ("1", "True")):
            env = {k: v for k, v in os.environ.items() if k != "ORCH_SCOUT"} | ({"ORCH_SCOUT": value} if value else {})
            out = subprocess.run([sys.executable, "-c", code], cwd=Path(scout.__file__).parent, env=env, capture_output=True, text=True)
            self.assertEqual(out.stdout.strip(), on, value)

    def test_a_later_attempt_gets_the_same_report_without_a_new_run(self):
        self.go()
        self.task["attempts"] = 2
        self.assertIn("src/big.py:10-20", self.go())
        self.assertEqual(len(self.runs), 1)

    def test_the_same_id_in_a_later_plan_gets_its_own(self):
        self.go()
        self.task["base"] = "999999"
        self.go()
        self.assertEqual(len(self.runs), 2)

    def test_a_failure_never_stops_the_task(self):
        for got in ({"error": "ikke færdig efter 6 min", "tok_in": 3}, OSError("dsh mangler")):
            with self.subTest(got):
                self.got = got
                self.assertEqual(self.go(), "")
                self.assertIn("Workeren går i gang uden", self.said[-1])
        self.assertEqual(self.final["tok_in"], 3)   # what it used still counts
        self.assertEqual(list(self.st.logs.glob("*.md")), [])

    def test_size_counts_only_text_in_the_project(self):
        (self.dir / "pic.png").write_bytes(b"\x89PNG\0" * 100000)
        with TemporaryDirectory() as other:
            out = Path(other) / "o.txt"
            out.write_text("a" * 500000)
            self.assertEqual(scout.text_kb(self.dir, ["pic.png", str(out), "../x", "logs", "a*b", "missing"]), 0)
        self.assertGreaterEqual(scout.text_kb(self.dir, ["big.py", "big.py"]), scout.MIN_KB)
        self.assertEqual(scout.text_kb(self.dir, ["big.py", "big.py"]), scout.text_kb(self.dir, ["big.py"]))

    def test_a_long_report_is_cut(self):
        text = scout.as_text("linje\n" * 5000)
        self.assertLess(len(text), scout.MAX_CHARS + 1000)
        self.assertIn("(afkortet)", text)

    def test_the_proxy_locks_it_like_a_helper(self):
        prompt = scout.make_prompt(self.dir, self.task, "ab12cd")
        scout.register(self.live, prompt)
        body = lambda text: json.dumps({"messages": [{"role": "user", "content": text}]}).encode()
        agent = self.live._agent_of(body(prompt.replace("\n", "\r\n")))   # as Windows writes it to stdin
        self.assertEqual(self.live._agent_starts(agent), "subagent spejder startet: finder stederne til opgaven")
        self.assertIsNone(self.live._agent_of(body("Du er worker i et orkestreret projekt." + scout.as_text(ANSWER))))


    def test_it_must_answer_in_its_last_call(self):
        self.assertEqual(self.requests(scout.MAX_CALLS), [None] * (scout.MAX_CALLS - 1) + ["none"])

    def test_it_must_answer_when_the_time_is_up(self):
        """The first call is always a search; with no time left the next one is the answer, and so is every later one."""
        self.assertEqual(self.requests(3, 0.05, pause=0.1), [None, "none", "none"])

    def test_a_local_model_gets_no_scout(self):
        """It takes minutes for it, and the worker waits. A report that is already there costs nothing, so it is still used."""
        with mock.patch.object(o, "is_cloud", lambda t: False):
            self.assertEqual(self.go(), "")
            self.assertEqual((self.runs, self.said, self.live.agents), ([], [], []))
        self.go()   # in the cloud
        self.task["attempts"] = 2
        with mock.patch.object(o, "is_cloud", lambda t: False):
            self.assertIn("src/big.py:10-20", self.go())
        self.assertEqual(len(self.runs), 1)

    def requests(self, n, answer_after=scout.ANSWER_AFTER_S, pause=0):
        """What reaches the model from the scout's n requests through the real proxy: the tool_choice of each."""
        seen = []

        class Model(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                d = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append(d.get("tool_choice"))
                self.server.last = d
                self.send_response(200)
                self.end_headers()

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Model)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        live = liveproxy.LiveProxy(f"http://127.0.0.1:{srv.server_address[1]}")
        try:
            prompt = scout.make_prompt(self.dir, self.task, "ab12cd")
            scout.register(live, prompt, answer_after)
            tools = [{"type": "function", "function": {"name": x}} for x in ("read", "pwsh")]
            for _ in range(n):
                body = json.dumps({"messages": [{"role": "user", "content": prompt}], "tools": tools}).encode()
                urllib.request.urlopen(urllib.request.Request(live.url + "/v1/chat/completions", body), timeout=10).read()
                time.sleep(pause)   # real time must pass: the clock in Windows only ticks every 16 ms
            self.assertEqual([t["function"]["name"] for t in srv.last["tools"]], ["read"])
            self.assertIn("ikke flere værktøjskald", srv.last["messages"][-1]["content"])
        finally:
            live.close()
            srv.shutdown()
            srv.server_close()
        return seen


class Run(unittest.TestCase):
    """The process itself, with a small program in the place of dsh."""

    def run_code(self, code, max_s=20):
        with TemporaryDirectory() as d:
            self.killed = []
            return scout.run([sys.executable, "-c", code], "opgaven", d, Path(d) / "err.txt",
                             lambda pid: (self.killed.append(pid), o.kill_tree(pid)), max_s)

    def test_reads_the_answer_and_the_tokens(self):
        got = self.run_code("import sys,json\nassert sys.stdin.read()=='opgaven'\n"
                            "print('støj')\nprint(json.dumps({'type':'status','phase':'step_end','usage':{'inputTokens':3,'outputTokens':4}}))\n"
                            f"print(json.dumps({{'type':'final','text':{ANSWER!r}}}))")
        self.assertEqual((got["answer"], got["tok_in"], got["tok_out"]), (ANSWER, 3, 4))
        self.assertEqual(self.killed, [])

    def test_stops_at_the_time_limit(self):
        t0 = time.time()
        got = self.run_code("import time; time.sleep(60)", 1)
        self.assertLess(time.time() - t0, 20)
        self.assertIn("ikke færdig", got["error"])
        self.assertEqual(len(self.killed), 1)

    def test_an_empty_answer_or_an_error_is_no_report(self):
        self.assertIn("error", self.run_code("pass"))
        got = self.run_code(f"import json\nprint(json.dumps({{'type':'final','text':{ANSWER!r},'reason':{{'error':'429 quota'}}}}))")
        self.assertNotIn("answer", got)


class Switch(unittest.TestCase):
    def ask(self, settings, run=None):
        with TemporaryDirectory() as d:
            (Path(d) / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
            return webview.helper_on(Path(d), run or {}, "scout", "ORCH_SCOUT", "0")

    def test_what_it_shows(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("ORCH_SCOUT", None)
            self.assertEqual([self.ask(s) for s in ({}, {"scout": "1"}, {"scout": "0"})], [False, True, False])
            self.assertIsNone(self.ask({"worker": "claude"}))
            self.assertIsNone(self.ask({}, {"worker": "hermes"}))

    def test_the_setting_reaches_the_run(self):
        """scout.py is loaded before the project's settings are read, so the choice must not be fixed at import."""
        for value, on in (("1", "True"), ("0", "False")):
            with self.subTest(value):
                self.assertEqual(webview.clean_settings({"scout": value}), ({"scout": value}, None))
                self.assertEqual(self.in_the_run({"scout": value}), on)

    def in_the_run(self, settings):
        with TemporaryDirectory() as d:
            (Path(d) / ".orch").mkdir()
            (Path(d) / ".orch/settings.json").write_text(json.dumps(settings), encoding="utf-8")
            code = "import sys; sys.argv = ['orchestrator.py', 'run', sys.argv[1]]; import orchestrator as o; print(o.scout.on())"
            env = {k: v for k, v in os.environ.items() if k != "ORCH_SCOUT"} | {"ORCH_CHILD": "1"}
            out = subprocess.run([sys.executable, "-c", code, d], cwd=Path(scout.__file__).parent, env=env, capture_output=True, text=True)
            self.assertTrue(out.stdout.strip(), out.stderr[-500:])
            return out.stdout.strip().splitlines()[-1]


class InThePrompt(unittest.TestCase):
    def test_the_worker_is_started_with_the_report(self):
        src = (Path(o.__file__)).read_text(encoding="utf-8")
        a, b = src.index("found = scout_report(st, task, cmd, final)"), src.index("_drive_worker(cmd, prompt, live, final, log, st)\n    finally")
        self.assertLess(a, b)
        self.assertIn("prompt += found", src[a:b])


if __name__ == "__main__":
    unittest.main()
