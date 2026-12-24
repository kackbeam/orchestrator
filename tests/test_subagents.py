"""dsh's subagents in the live proxy: known by their first message, named in the live file and the log, and never
mixed with the worker's own model calls. Also the overlay and the prompt that let the worker use them."""
import json, sys, threading, unittest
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

    def test_a_subagent_may_not_run_the_test(self):
        blocked = []
        self.p.on_block = lambda *a: blocked.append(a)
        self.p.task_test = "python tools\\test_x.py; if ($LASTEXITCODE -ne 0) { exit 1 }"
        cmd = {"command": "python tools\\test_x.py"}
        with mock.patch.object(Model, "do_POST", self.shell(cmd)):
            self.assertIn(b"test_x.py", self.ask("start"))          # the worker itself may
            self.p._note_agents({"agent": None, "tools": [["subagent", json.dumps({"prompt": "Find Y"}), (0, "w1")]]})
            raw = self.ask("Find Y")
        self.assertNotIn(b"test_x.py", raw)
        self.assertIn(b"BLOKERET", raw)
        self.assertEqual([(b[1], b[2]) for b in blocked], [("test", "agent-1")])

    def shell(self, args):
        def do_POST(h):
            h.rfile.read(int(h.headers["Content-Length"]))
            h.send_response(200)
            h.end_headers()
            h.wfile.write(chunk(tool_calls=[tool("pwsh", args)]) + chunk("tool_calls") + b"data: [DONE]\n\n")
        return do_POST

    def test_what_is_a_test_run(self):
        test = "python tools\\test_a.py; if ($LASTEXITCODE -ne 0) { exit 1 }; python tools\\test_b.py"
        for c in ("python tools\\test_a.py", "python -u tools/test_b.py 2>&1", "cd x; python .orch\\logs\\bridge\\koer_test.py",
                  "$o = python tools\\test_a.py", "& .\\tools\\test_a.py", "python .orch/logs/bridge/koer_test.py --vent abc",
                  "pwsh -File tools\\test_a.py", "python tools\\test_a.py | Select-Object -Last 5"):
            with self.subTest(command=c):
                self.assertTrue(liveproxy.runs_test(c, test))
        for c in ("Get-Content tools\\test_a.py", "Select-String -Path tools\\test_a.py -Pattern x", "rg foo tools/test_a.py", "python tools\\other.py",
                  "python tools\\other.py tools\\test_a.py", "python -c \"print(open('tools/test_a.py').read())\"", "git diff tools/test_a.py", "", None):
            with self.subTest(command=c):
                self.assertFalse(liveproxy.runs_test(c, test))
        self.assertTrue(liveproxy.runs_test("cd app; npm test", "npm test"))
        self.assertFalse(liveproxy.runs_test("npm ls", "npm test"))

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


class Setup(unittest.TestCase):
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
        self.assertIn("En hjælper må ALDRIG køre opgavens test eller koer_test.py", cloud)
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
        for i in ("tool-workflow", "tool-subagent-fork", "mcp-browser"):
            self.assertIn(f"\n- id: {i}\n  disabled: true\n", text)
        self.assertNotIn("- id: tool-subagent\n", text)   # the prompt tells the worker to use it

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
