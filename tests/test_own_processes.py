"""A command that stops programs by name never reaches the worker's harness: they could be the user's own."""
import json, sys, threading, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import liveproxy
from liveproxy import kills_by_name

REAL = ("$procs = Get-Process -Name 'chrome','msedge' -ErrorAction SilentlyContinue; if ($procs) { $procs | ForEach-Object { "
        "echo \"drab: $($_.Id)\"; Stop-Process -Id $_.Id -Force } } else { echo \"ingen\" }")
BAD = [REAL, "taskkill /F /IM chrome.exe", "taskkill //IM node.exe //F", "taskkill /FI \"IMAGENAME eq chrome.exe\"",
       "Stop-Process -Name chrome -Force", "stop-process -force -processname msedge", "Get-Process chrome | Stop-Process", "gps chrome | kill",
       "Get-Process python | ForEach-Object { $_.Kill() }", "pwsh -Command \"Stop-Process -Name chrome\"", "cd x; pkill -f chrome",
       "python -c \"import subprocess; subprocess.run(['taskkill','/F','/IM','chrome.exe'])\"",
       "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | ForEach-Object { Stop-Process -Id $_.ProcessId }",
       "wmic process where name='chrome.exe' delete",
       "python -c \"import psutil\nfor p in psutil.process_iter():\n  if p.name()=='chrome.exe': p.kill()\"",
       "$p = Start-Process a -PassThru; Stop-Process -Id $p.Id; Get-Process chrome | Stop-Process"]
GOOD = ["Stop-Process -Id 1234 -Force", "taskkill /F /T /PID 1234", "Get-Process -Name chrome", "Get-Process -Id 5 | Stop-Process",
        "$p = Start-Process chrome -PassThru; Start-Sleep 2; Get-Process chrome; Stop-Process -Id $p.Id -Force",
        "$p = Start-Process x -PassThru; Get-Process x; $p.Kill()", "Get-Process chrome; Stop-Process -Id 77",
        "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*devserver.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId }",
        "Select-String -Path a.py -Pattern 'taskkill /IM'", "rg \"Stop-Process -Name\" tools", "git log --grep 'pkill x'",
        "python tools\\test.py", "npm run kill-port", "", None]


def ev(fin=None, **delta):
    return ("data: " + json.dumps({"choices": [{"delta": delta, "finish_reason": fin}]}) + "\n\n").encode()


def call(name, args, i=0, ident="c1"):
    return {"index": i, "id": ident, "function": {"name": name, "arguments": args}}


class Model(BaseHTTPRequestHandler):
    parts, wait = [], None

    def log_message(self, *a):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200)
        self.end_headers()
        for p in Model.parts:
            if p is None:
                Model.wait.wait(5)
                continue
            self.wfile.write(p)
            self.wfile.flush()


class Rule(unittest.TestCase):
    def test_by_name(self):
        for c in BAD:
            with self.subTest(command=c):
                self.assertTrue(kills_by_name(c))

    def test_its_own_or_only_looking(self):
        for c in GOOD:
            with self.subTest(command=c):
                self.assertFalse(kills_by_name(c))

    def test_the_replacement_is_harmless(self):
        self.assertFalse(kills_by_name(liveproxy.BLOCKED_CMD))
        self.assertEqual(liveproxy.BLOCKED_CMD.count("'"), 2)   # one whole PowerShell string


class Stream(unittest.TestCase):
    def setUp(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), Model)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.p = liveproxy.LiveProxy(f"http://127.0.0.1:{srv.server_address[1]}")
        for s in (srv, self.p.server):
            self.addCleanup(s.server_close)
            self.addCleanup(s.shutdown)
        self.told, Model.wait = [], threading.Event()
        self.p.on_block = lambda command, why, agent: self.told.append(command)

    def open(self, *parts):
        Model.parts = [*parts]
        r = Request(self.p.url + "/v1/chat/completions", json.dumps({"messages": [], "stream": True}).encode())
        return urlopen(r, timeout=20)

    def calls(self, raw):
        out = []
        for line in raw.splitlines():
            if line.startswith(b"data: {"):
                for ch in json.loads(line[6:])["choices"]:
                    for tc in ch["delta"].get("tool_calls") or []:
                        liveproxy.add_tool_call(out, tc, tc["function"])
        return [(n, json.loads(a)) for n, a, _ in out]

    def test_only_the_bad_call_is_replaced(self):
        parts = [ev(content="Rydder op æøå"), ev(tool_calls=[call("read", '{"path": "a.py"}')]),
                 ev(tool_calls=[call("bash", json.dumps({"command": REAL, "workdir": "C:\\x"}), 1, "c2")]),
                 ev(tool_calls=[call("pwsh", '{"command": "dir"}', 2, "c3")]), ev("tool_calls"), b"data: [DONE]\n\n"]
        with self.open(*parts) as f:
            raw = f.read()
        self.assertEqual(self.calls(raw), [("read", {"path": "a.py"}), ("pwsh", {"command": liveproxy.BLOCKED_CMD, "workdir": "C:\\x"}),
                                           ("pwsh", {"command": "dir"})])
        self.assertTrue(raw.endswith(b"data: [DONE]\n\n"))
        self.assertEqual(len(self.told), 1)
        self.assertIn("Get-Process", self.told[0])

    def test_arguments_in_pieces_and_lines_cut_anywhere(self):
        args = json.dumps({"command": "taskkill /F /IM chrome.exe"})
        whole = ev(tool_calls=[call("pwsh", "")]) + b"".join(
            ev(tool_calls=[{"index": 0, "function": {"arguments": args[i:i + 5]}}]) for i in range(0, len(args), 5)) + ev("tool_calls") + b"data: [DONE]\n\n"
        with self.open(*[whole[i:i + 37] for i in range(0, len(whole), 37)]) as f:
            self.assertEqual(self.calls(f.read()), [("pwsh", {"command": liveproxy.BLOCKED_CMD})])

    def test_other_answers_are_byte_for_byte_the_same(self):
        for parts in ([ev(content="hej æøå"), ev("stop"), b"data: [DONE]\n\n"],
                      [ev(tool_calls=[call("pwsh", '{"command": "dir"}')]), ev("tool_calls"), b"data: [DONE]\n\n"],
                      [ev(tool_calls=[call("pwsh", '{"command": "dir"}')], fin="tool_calls"), b"data: [DONE]"],
                      [ev(tool_calls=[call("pwsh", '{"command": "dir"}')])]):       # the server never says that it is over
            with self.subTest(parts=parts), self.open(*parts) as f:
                self.assertEqual(f.read(), b"".join(parts))
        self.assertEqual(self.told, [])

    def test_text_comes_at_once_and_the_command_only_when_it_is_whole(self):
        with self.open(ev(content="straks"), ev(tool_calls=[call("pwsh", '{"command": "taskkill')]), None,
                       ev(tool_calls=[{"index": 0, "function": {"arguments": ' /IM a.exe"}'}}]), ev("tool_calls")) as f:
            self.assertIn(b"straks", f.readline())
            self.assertFalse(Model.wait.is_set())
            Model.wait.set()
            rest = f.read()
        self.assertNotIn(b"taskkill", rest)


if __name__ == "__main__":
    unittest.main()
