"""dsh's subagents in the live proxy: known by their first message, named in the live file and the log, and never
mixed with the worker's own model calls. Also the overlay and the prompt that let the worker use them."""
import json, os, subprocess, sys, threading, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import liveproxy
import orchestrator as o
import webview


def chunk(fin=None, **delta):
    return ("data: " + json.dumps({"choices": [{"delta": delta, "finish_reason": fin}]}) + "\n\n").encode()


def tool(name, args, i=0, ident="c1"):
    return {"index": i, "id": ident, "function": {"name": name, "arguments": json.dumps(args)}}


class Model(BaseHTTPRequestHandler):
    """Answers by the last message; a request that says "vent" waits for `gate` before its second half."""
    gate, half = threading.Event(), threading.Event()
    seen = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Model.seen.append(body)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        last = body["messages"][-1]["content"]
        last = last if isinstance(last, str) else "".join(x["text"] for x in last)
        if last == "start":
            self.wfile.write(chunk(tool_calls=[tool("subagent", {"prompt": "Find X i koden", "description": "Find X"}),
                                               tool("subagent", {"prompt": "Læs log", "description": "Log", "name": "kigger"}, 1, "c2")]))
            self.wfile.write(chunk("tool_calls"))
        elif last == "vent":
            self.wfile.write(chunk(content="første halvdel, "))
            self.wfile.flush()
            Model.half.set()
            Model.gate.wait(10)
            self.wfile.write(chunk(content="anden halvdel") + chunk("stop"))
        elif last.startswith("Find X"):
            self.wfile.write(chunk(tool_calls=[tool("grep", {"pattern": "X"})]) + chunk("tool_calls"))
        else:
            self.wfile.write(chunk(content="X står i a.py:3") + chunk("stop"))
        self.wfile.write(b"data: [DONE]\n\n")


class Proxy(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        Model.gate, Model.half, Model.seen = threading.Event(), threading.Event(), []
        srv = ThreadingHTTPServer(("127.0.0.1", 0), Model)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.p = liveproxy.LiveProxy(f"http://127.0.0.1:{srv.server_address[1]}")
        for s in (srv, self.p.server):
            self.addCleanup(s.server_close)
            self.addCleanup(s.shutdown)
        self.live = Path(self.tmp.name) / "live.txt"
        self.p.reset(self.live)
        self.log = []
        self.p.on_agent = self.log.append

    def ask(self, *texts):
        roles = ["user", "assistant"]
        body = {"messages": [{"role": roles[i % 2], "content": t} for i, t in enumerate(texts)], "stream": True}
        r = Request(self.p.url + "/v1/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"})
        with urlopen(r, timeout=20) as f:
            return f.read()

    def text(self):
        return self.live.read_text(encoding="utf-8")

    def test_named_in_the_log_and_the_live_file(self):
        self.ask("start")
        self.assertEqual(self.log, [])                       # nothing before it really runs
        self.ask("Find X i koden\n\nYour final answer is delivered automatically")
        self.ask("Find X i koden\n\nYour final", "…", "fund")
        self.assertEqual(self.log[:2], ["subagent agent-1 startet: Find X", "subagent agent-1 ▸ grep: X"])
        self.assertRegex(self.log[2], r"^subagent agent-1 færdig \(0:0\d min, 2 modelkald, 1 værktøjskald, \d+ tokens\): X står i a\.py:3$")
        self.assertRegex(self.text(), r"===== modelkald #2 kl\. [\d:]+ \(🧩 subagent agent-1: Find X · prompt \d+ KB\) =====")
        self.ask("Læs log", "…", "mere")
        self.assertEqual(self.log[3], "subagent kigger startet: Log")

    def test_known_in_dsh_0_3(self):
        """0.3 sends the text in parts and puts a line before the task."""
        self.ask("start")
        self.ask([{"type": "text", "text": t} for t in ("Agent lead sent a message: ", "Læs log", "Your final answer is")])
        self.assertEqual(self.log[0], "subagent kigger startet: Log")

    def test_the_workers_own_calls_are_not_a_subagent(self):
        self.ask("start")
        self.ask("start", "Find X i koden", "videre")          # its own request, with the task in an old answer
        self.assertEqual(self.log, [])
        self.assertNotIn("🧩", self.text())

    def test_two_with_the_same_task_are_two(self):
        def note(ident):
            self.p._note_agents({"agent": None, "tools": [["subagent", json.dumps({"prompt": "Find Y", "description": "Y"}), (0, ident)]]})

        def request(*ids, answers=0):
            msgs = [{"role": "user", "content": "Find Y\n\nYour final answer"}]
            msgs += [{"role": "assistant", "content": "", "tool_calls": [{"id": i}]} for i in ids] + [{"role": "assistant", "content": "x"}] * answers
            a = self.p._agent_of(json.dumps({"messages": msgs}).encode())
            self.p._agent_starts(a)
            return a["name"]
        note("w1")
        note("w1")                                                  # the same answer once more
        self.assertEqual(len(self.p.agents), 1)
        self.assertEqual(request(), "agent-1")
        self.p.agents[0]["ids"].add("t1")
        self.p.agents[0]["t0"] -= 10
        note("w1")
        self.assertEqual(len(self.p.agents), 1)
        self.assertEqual(request(), "agent-1")                      # its first request once more: there is no other yet
        note("w2")
        self.assertEqual(request(), "agent-2")
        self.p.agents[1]["ids"].add("t2")
        self.assertEqual([request("t1"), request("t2"), request("t1")], ["agent-1", "agent-2", "agent-1"])
        self.assertEqual(request(answers=1), "agent-2")             # nothing to go by: the newest

    def calls(self, *tools):
        def do_POST(h):
            Model.seen.append(json.loads(h.rfile.read(int(h.headers["Content-Length"]))))
            h.send_response(200)
            h.end_headers()
            first = [tool(n, a, i, f"c{i}") for i, (n, a) in enumerate(tools)]
            for tc in first:   # the arguments in two pieces, as a cloud model sends them
                tc["function"]["arguments"], tc["rest"] = tc["function"]["arguments"][:3], tc["function"]["arguments"][3:]
            rest = [{"index": tc["index"], "function": {"arguments": tc.pop("rest")}} for tc in first]
            h.wfile.write(chunk(tool_calls=first) + chunk(tool_calls=rest) + chunk("tool_calls") + b"data: [DONE]\n\n")
        return do_POST

    @staticmethod
    def received(raw):
        """The tool calls the harness gets: [(name, arguments)]."""
        got = []
        for line in raw.decode("utf-8").splitlines():
            if line.startswith("data: {"):
                for ch in json.loads(line[6:])["choices"]:
                    for tc in ch["delta"].get("tool_calls") or []:
                        liveproxy.add_tool_call(got, tc, tc["function"])
        return [(n, json.loads(x)) for n, x, _ in got]

    def request(self, *messages):
        tools = [{"type": "function", "function": {"name": n}} for n in ("read", "grep", "glob", "pwsh", "edit", "write", "apply_patch",
                                                                          "subagent", "job_kill", "mcp__craft__core_overview_show", "new_tool")]
        r = Request(self.p.url + "/v1/chat/completions", json.dumps({"messages": list(messages), "tools": tools, "stream": True}).encode(),
                    {"Content-Type": "application/json"})
        with urlopen(r, timeout=20) as f:
            return self.received(f.read()), [x["function"]["name"] for x in Model.seen[-1]["tools"]]

    def test_a_subagent_can_only_read_and_search(self):
        blocked, writes = [], [("pwsh", {"command": "Set-Content x.py 1"}), ("bash", {"command": "ls"}), ("write", {"file_path": "x.py", "content": "1"}),
                               ("edit", {"file_path": "x.py"}), ("apply_patch", {"input": "*** Begin Patch"}), ("subagent", {"prompt": "y"}), ("new_tool", {"a": 1})]
        reads = [("read", {"file_path": "x.py"}), ("grep", {"pattern": "x"}), ("mcp__craft__core_overview_show", {"a": 1})]
        self.p.on_block = lambda *a: blocked.append(a)
        with mock.patch.object(Model, "do_POST", self.calls(*writes, *reads)):
            got, tools = self.request({"role": "user", "content": "opgaven"})      # the worker itself may do it all
            self.assertEqual(([n for n, _ in got], len(tools), blocked), (["pwsh", "pwsh"] + [n for n, _ in writes[2:] + reads], 11, []))
            self.p._note_agents({"agent": None, "tools": [["subagent", json.dumps({"prompt": "Find Y"}), (0, "w1")]]})
            got, tools = self.request({"role": "user", "content": "Find Y"})
        self.assertEqual(tools, ["read", "grep", "glob", "mcp__craft__core_overview_show"])
        self.assertEqual(got[len(writes):], reads)
        for name, args in got[:len(writes)]:
            self.assertEqual(name, "pwsh")
            self.assertTrue(args["command"].startswith("Write-Output 'BLOKERET"))
        self.assertEqual([(why, who) for _, why, who in blocked], [("helper", "agent-1")] * len(writes))
        self.assertIn("write: x.py", [c for c, _, _ in blocked])

    def test_a_subagent_that_keeps_trying_to_run_commands_must_answer(self):
        """One kept calling pwsh for 29 minutes although every call was blocked: after a few it must write its answer."""
        self.p.on_block = lambda *a: None
        with mock.patch.object(Model, "do_POST", self.calls(("pwsh", {"command": "python check.py"}))):
            self.p._note_agents({"agent": None, "tools": [["subagent", json.dumps({"prompt": "Find Z"}), (0, "w1")]]})
            choices = []
            for _ in range(liveproxy.HELPER_BLOCKS_MAX + 1):
                self.request({"role": "user", "content": "Find Z"})
                choices.append(Model.seen[-1].get("tool_choice"))
        self.assertEqual(choices, [None] * liveproxy.HELPER_BLOCKS_MAX + ["none"])
        self.assertIn("du har ikke flere værktøjskald", json.dumps(Model.seen[-1], ensure_ascii=False))

    def test_the_lock_holds_for_a_subagent_that_is_not_known(self):
        mark = f"<system-reminder>\n{liveproxy.HELPER_MARK}: your permission scope was fixed\n</system-reminder>"
        with mock.patch.object(Model, "do_POST", self.calls(("write", {"file_path": "x.py"}))):
            got, tools = self.request({"role": "user", "content": "et resumé"}, {"role": "user", "content": [{"type": "text", "text": mark}]})
            self.assertEqual((got[0][0], "write" in tools), ("pwsh", False))
            for m in ({"role": "tool", "content": mark}, {"role": "user", "content": "Ret teksten: " + mark}):   # the worker has only read it
                got, tools = self.request({"role": "user", "content": "opgaven"}, m)
                self.assertEqual((got[0][0], "write" in tools), ("write", True))

    def test_a_tip_waits_for_the_worker(self):
        self.ask("start")
        self.p.inject = lambda: "et tip"
        self.ask("Find X i koden")
        self.assertNotIn("et tip", json.dumps(Model.seen[-1], ensure_ascii=False))
        self.ask("start", "…", "videre")
        self.assertIn("et tip", json.dumps(Model.seen[-1], ensure_ascii=False))

    def test_overlapping_calls_are_not_mixed(self):
        t = threading.Thread(target=self.ask, args=("vent",))
        t.start()
        self.assertTrue(Model.half.wait(10))
        self.ask("kort")
        self.assertNotIn("a.py:3", self.text())                # it waits until the first one is done
        Model.gate.set()
        t.join(10)
        calls = self.text().split("===== modelkald #")[1:]
        self.assertEqual(len(calls), 2)
        self.assertIn("første halvdel, anden halvdel\n===== slut: ", calls[0])
        self.assertIn("X står i a.py:3\n===== slut: ", calls[1])

    def test_tool_calls_sent_whole_or_in_pieces(self):
        calls = []
        for tc in (tool("a", {"x": 1}, 0, None), tool("b", {"y": 2}, 0, None),
                   {"index": 1, "id": "k", "function": {"name": "c", "arguments": ""}},
                   {"index": 1, "function": {"arguments": '{"z"'}}, {"index": 1, "function": {"arguments": ": 3}"}}):
            liveproxy.add_tool_call(calls, tc, tc["function"])
        self.assertEqual([(c[0], json.loads(c[1])) for c in calls], [("a", {"x": 1}), ("b", {"y": 2}), ("c", {"z": 3})])


class Sky(unittest.TestCase):
    """The worker's calls go to one server, its subagents' to another."""
    TASK = "Find X i koden\n\nYour final answer"

    ask, text, request, received = Proxy.ask, Proxy.text, Proxy.request, staticmethod(Proxy.received)

    def setUp(self):
        Proxy.setUp(self)
        test = self
        self.sky, self.status, self.bills = [], 200, []

        class Cloud(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                test.sky.append((self.path, dict(self.headers), body))
                self.send_response(test.status)
                self.end_headers()
                if test.status == 200:
                    self.wfile.write(chunk(content="fra skyen") + chunk("stop") + b'data: {"choices": [], "usage": {"prompt_tokens": 90, "completion_tokens": 7}}\n\n')
                else:
                    self.wfile.write(b'{"error": "nede"}')
        srv = ThreadingHTTPServer(("127.0.0.1", 0), Cloud)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.route = liveproxy.Route(f"http://127.0.0.1:{srv.server_address[1]}/zen/v1", "sky-model", "hemmelig", "Skyen",
                                     headers=lambda talk: {"x-session": talk}, on_usage=self.bills.append)
        self.p.helpers = lambda: self.route
        self.p.extra = {"reasoning_effort": "low"}

    def test_only_the_subagent_goes_to_the_cloud(self):
        self.ask("start")
        self.assertEqual((len(Model.seen), self.sky), (1, []))
        self.assertIn("fra skyen", self.ask(self.TASK).decode())
        self.assertEqual(len(Model.seen), 1)
        path, headers, body = self.sky[0]
        self.assertEqual((path, body["model"]), ("/zen/v1/chat/completions", "sky-model"))
        self.assertEqual((headers["Authorization"], headers["x-session"]), ("Bearer hemmelig", f"{self.p.session}-1"))
        self.assertNotIn("reasoning_effort", body)               # that level is the worker's
        self.assertEqual(self.log[0], "subagent agent-1 startet: Find X (☁ sky-model)")
        self.assertIn("☁ sky-model", self.text())
        self.assertEqual(self.bills, [{"prompt_tokens": 90, "completion_tokens": 7}])
        self.assertNotIn("hemmelig", self.text() + str(self.log) + str(Model.seen))

    def test_it_can_still_only_read(self):
        self.ask("start")
        with mock.patch.object(Model, "seen", self.seen_in_the_cloud()):
            self.request({"role": "user", "content": self.TASK})
        self.assertEqual([t["function"]["name"] for t in self.sky[0][2]["tools"]], ["read", "grep", "glob", "mcp__craft__core_overview_show"])

    @staticmethod
    def seen_in_the_cloud():
        return [{"tools": []}]                                   # request() looks here for what the worker's server got

    def test_a_cloud_that_refuses_gives_the_call_to_the_workers_model(self):
        self.status = 503
        self.ask("start")
        got = self.received(self.ask(self.TASK))
        self.assertEqual(got, [("grep", {"pattern": "X"})])       # answered by the worker's own model
        self.assertEqual((len(self.sky), len(Model.seen)), (1, 2))
        self.ask("Læs log", "…", "mere")
        self.assertEqual(len(self.sky), 1)                       # not asked again in this attempt
        told = [x for x in self.log if "svarer ikke" in x]
        self.assertEqual(len(told), 1)
        self.assertIn("Skyen svarer ikke (HTTP 503", told[0])
        self.assertEqual(self.bills, [])
        self.p.reset(self.live)
        self.status = 200
        self.ask("start")
        self.ask(self.TASK)
        self.assertEqual(len(self.sky), 2)                       # a new attempt tries it again

    def test_a_cloud_that_is_not_there(self):
        self.route.port = 1
        self.ask("start")
        self.assertEqual(self.received(self.ask(self.TASK)), [("grep", {"pattern": "X"})])
        self.assertEqual(self.sky, [])

    def test_no_route_now(self):
        self.p.helpers = lambda: None                            # as when the day's budget is used up
        self.ask("start")
        self.ask(self.TASK)
        self.assertEqual((len(self.sky), len(Model.seen)), (0, 2))


class Setup(unittest.TestCase):
    def test_where_the_subagents_run(self):
        cfg = {"provider": "opencode", "label": "OpenCode Go", "base_url": "https://sky.test/zen/v1", "key": "k", "key_env": "K", "cloud_model": "hy4-flash"}
        said = []

        def ask(setting, off=False, **more):
            with mock.patch.dict(os.environ, {"ORCH_SUBAGENTS": setting}), mock.patch.object(o, "NO_CLOUD", off), mock.patch.object(o, "say", said.append), \
                    mock.patch.object(o, "cloud_config", return_value={**cfg, **more}):
                return o.helper_route(liveproxy)
        self.assertEqual([ask("1"), ask("0"), ask("cloud", off=True), ask("cloud", key="")], [None] * 4)
        self.assertEqual([s for s in said if "slået fra (" in s], ["Subagenter: slået fra (vælg Samme model eller Sky under 👾 Crew)"])   # only for "0"
        r = ask("cloud")
        self.assertEqual(said[-1], "Subagenter: samme model som workeren. Er workeren lokal: hy4-flash via OpenCode Go (sky)")
        self.assertEqual((r.host, r.path, r.model, r.key), ("sky.test", "/zen/v1/chat/completions", "hy4-flash", "k"))
        self.assertIn("x-opencode-session", r.headers("abc"))
        with mock.patch.dict(os.environ, {"ORCH_SUBAGENTS": "cloud"}):
            self.assertTrue(o.subagents_on())
        with mock.patch.object(o, "WORKER", "dsh"):
            text = o.subagent_txt({"id": "M1.T1", "base": "abc"}, False, True)
        self.assertIn(f"Højst {o.SUBAGENTS_CLOUD} ad gangen. De kører på en anden", text)

    def test_its_use_is_counted(self):
        with mock.patch.object(o, "ledger") as led, mock.patch.object(o, "spend") as spent, mock.patch.object(o, "CURRENT_TASK", {"id": "M1.T1"}):
            o.helper_spend({"provider": "opencode", "cloud_model": "hy4-flash"},
                           {"prompt_tokens": 100, "completion_tokens": 5, "prompt_tokens_details": {"cached_tokens": 60}})
            spent.assert_not_called()                            # a subscription has no price per call
            o.helper_spend({"provider": "deepseek", "cloud_model": "deepseek-flash"}, {"prompt_tokens": 10**6, "completion_tokens": 0})
        self.assertGreater(spent.call_args[0][0], 0)
        e = led.call_args_list[0][0][0]
        self.assertEqual((e["task"], e["kind"], e["in"], e["cache"], e["out"], e["usd"]), ("M1.T1", "subagent", 40, 60, 5, 0))

    def test_sky_on_the_page(self):
        self.assertEqual(webview.clean_settings({"subagents": "cloud"}), ({"subagents": "cloud"}, None))
        with TemporaryDirectory() as d, mock.patch.dict(os.environ):
            os.environ.pop("ORCH_SUBAGENTS", None)

            def ask(settings, run=None):
                (Path(d) / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
                return webview.subagents_sky(Path(d), run or {}), webview.helper_on(Path(d), {}, "subagents", "ORCH_SUBAGENTS")
            self.assertEqual(ask({"subagents": "1", "cloud": "reviews"}), (None, True))
            self.assertEqual(ask({"subagents": "cloud", "cloud": "reviews"}), ("on", True))
            self.assertEqual(ask({"subagents": "cloud", "cloud": "off"}), ("off", True))
            self.assertEqual(ask({"subagents": "cloud"}, {"no_cloud": True}), ("off", True))

    def test_prompt_only_for_dsh_in_a_real_run(self):
        with mock.patch.object(o, "WORKER", "dsh"):
            self.assertEqual(o.subagent_txt({"id": "W1"}, False), "")
            local, cloud = (o.subagent_txt({"id": "M1.T1", "base": "abc"}, c) for c in (False, True))
        self.assertIn("Kun én ad gangen", local)
        self.assertIn(f"Højst {o.SUBAGENTS_CLOUD} ad gangen", cloud)
        self.assertNotIn("{", local + cloud)
        self.assertIn(f"mere end ca. {o.SUBAGENT_FILES} filer", local)
        self.assertIn("SKAL du sende en", local)
        self.assertIn("ud over dem, opgaven nævner", local)
        self.assertIn("Den kan KUN læse og søge", cloud)
        with mock.patch.object(o, "WORKER", "claude"):
            self.assertEqual(o.subagent_txt({"id": "M1.T1", "base": "abc"}, False), "")

    def test_large_files_are_read_in_parts(self):
        self.assertIn(f"over ca. {o.BIG_FILE_LINES} linjer", o.BIG_FILE_TXT)
        self.assertIn(f'"limit": {o.BIG_FILE_LINES}', o.BIG_FILE_TXT)
        self.assertNotIn("{", o.BIG_FILE_TXT)

    def test_overlay(self):
        self.assertEqual(o.subagent_patch(False), "\n- id: subagent\n  config:\n    maxActiveSubagents: 1\n")

    def test_unused_tools_are_off_but_the_subagent_is_not(self):
        text = o.tools_off_patch()
        for i in ("tool-workflow", "tool-subagent-fork", "mcp-browser", "tool-goal", "tool-skill"):
            self.assertIn(f"\n- id: {i}\n  disabled: true\n", text)
        self.assertNotIn("- id: tool-subagent\n", text)   # the prompt tells the worker to use it

    def test_turned_off_the_tools_and_the_rule_are_gone(self):
        with mock.patch.dict(os.environ, {"ORCH_SUBAGENTS": "0"}), mock.patch.object(o, "WORKER", "dsh"):
            text = o.tools_off_patch()
            self.assertEqual(o.subagent_txt({"id": "M1.T1", "base": "abc"}, True), "")
        for i in ("tool-subagent", "tool-subagent-control", "tool-goal"):
            self.assertIn(f"\n- id: {i}\n  disabled: true\n", text)
        self.assertNotIn('"subagent"', o.BIG_FILE_TXT)   # this rule stays when they are off

    def test_the_switch(self):
        def ask(settings, run=None):
            (Path(d) / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
            return webview.helper_on(Path(d), run or {}, "subagents", "ORCH_SUBAGENTS")
        with TemporaryDirectory() as d, mock.patch.dict(os.environ):
            os.environ.pop("ORCH_SUBAGENTS", None)
            self.assertEqual([ask(s) for s in ({}, {"subagents": "1"}, {"subagents": "0"}, {"scout": "0"})], [True, True, False, True])
            self.assertIsNone(ask({"worker": "claude"}))
            self.assertIsNone(ask({}, {"worker": "claude"}))

    def test_the_setting_reaches_the_run(self):
        self.assertEqual(webview.clean_settings({"subagents": "0"}), ({"subagents": "0"}, None))
        with TemporaryDirectory() as d:
            (Path(d) / ".orch").mkdir()
            (Path(d) / ".orch/settings.json").write_text('{"subagents": "0", "scout": "1"}', encoding="utf-8")
            code = "import sys; sys.argv = ['orchestrator.py', 'run', sys.argv[1]]; import orchestrator as o; print(o.subagents_on(), o.scout.on())"
            env = {k: v for k, v in os.environ.items() if k not in ("ORCH_SUBAGENTS", "ORCH_SCOUT")} | {"ORCH_CHILD": "1"}
            out = subprocess.run([sys.executable, "-c", code, d], cwd=Path(o.__file__).parent, env=env, capture_output=True, text=True)
            self.assertEqual(out.stdout.strip().splitlines()[-1:], ["False True"], out.stderr[-500:])

    def test_log_line_shows_what_it_is_for(self):
        self.assertEqual(o._args_summary({"prompt": "lang " * 200, "description": "Find X"}), "Find X")
        self.assertEqual(o._args_summary({"timeout_ms": 600000}), "op til 600 s")
        self.assertEqual(o._args_summary({"input": "*** Begin Patch\n*** Update File: a.py\n@@\n-x\n*** Delete File: b.py\n*** End Patch"}), "a.py, b.py")

    def test_its_plan_is_not_the_workers(self):
        with TemporaryDirectory() as d:
            f = Path(d) / "M1.T1-1.live.txt"
            f.write_text("===== modelkald #1 kl. 10:00:00 (prompt 1 KB) =====\n--- værktøjskald ---\n"
                         '[todo_write] {"todos": [{"content": "workerens", "status": "pending"}]}\n===== slut: 1 tokens på 0.0 min =====\n'
                         "===== modelkald #2 kl. 10:00:01 (🧩 subagent agent-1: Find X · prompt 1 KB) =====\n--- værktøjskald ---\n"
                         '[todo_write] {"todos": [{"content": "subagentens", "status": "pending"}]}\n===== slut: 1 tokens på 0.0 min =====\n',
                         encoding="utf-8")
            self.assertEqual([x["t"] for x in webview.live_todo(f)["todos"]], ["workerens"])

    def test_a_patch_moves_the_plan_on(self):
        with TemporaryDirectory() as d:
            f = Path(d) / "M1.T1-1.live.txt"
            f.write_text("===== modelkald #1 kl. 10:00:00 (prompt 1 KB) =====\n--- tænker ---\n1. Ret a.py først\n2. Ret b.py bagefter\n"
                         "--- værktøjskald ---\n" '[apply_patch] {"input": "*** Begin Patch\\n*** Update File: src/a.py\\n@@\\n-x\\n+y\\n*** End Patch"}\n'
                         "===== slut: 1 tokens på 0.0 min =====\n", encoding="utf-8")
            self.assertEqual([x["s"] for x in webview.live_todo(f)["plan"]["items"]], ["now", "open"])


if __name__ == "__main__":
    unittest.main()
