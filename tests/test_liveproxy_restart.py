"""A model call that goes round in circles is cut off and asked again with the guard's tip, inside the same answer."""
import json
import sys
import threading
import time
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import liveproxy  # noqa: E402

LOOP = "Hmm, er det register A eller register B? Jeg tror, det er A. Nej, vent, det er B. " * 5


def sse(**d):
    finish = d.pop("finish", None)
    return ("data: " + json.dumps({"choices": [{"delta": d, "finish_reason": finish}]}) + "\n\n").encode()


class RestartTest(unittest.TestCase):
    def setUp(self):
        self.bodies, self.hung_up, self.tool_first, self.loops, self.chunked = [], threading.Event(), False, 1, False
        test = self

        class Fake(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def out(self, data):
                self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data) if test.chunked else data)
                self.wfile.flush()

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                side = body["messages"][0]["content"].startswith("titel")
                if not side:
                    test.bodies.append(body)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header(*(("Transfer-Encoding", "chunked") if test.chunked else ("Connection", "close")))
                self.end_headers()
                try:
                    if not side and len(test.bodies) <= test.loops:
                        if test.tool_first:
                            self.out(sse(tool_calls=[{"index": 0, "function": {"name": "write", "arguments": "{"}}]))
                        for _ in range(60):       # about 1 s, or until the proxy hangs up
                            piece = sse(reasoning_content=LOOP)
                            self.out(piece[:40])     # an event may arrive in two parts
                            self.out(piece[40:])
                            time.sleep(0.01)
                    self.out(sse(content="FÆRDIG") + sse(finish="stop") + b"data: [DONE]\n\n")
                    if test.chunked:
                        self.wfile.write(b"0\r\n\r\n")
                except OSError:
                    test.hung_up.set()
                    self.close_connection = True

        fake = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=fake.serve_forever, daemon=True).start()
        self.addCleanup(fake.server_close)
        self.addCleanup(fake.shutdown)
        self.p = liveproxy.LiveProxy(f"http://127.0.0.1:{fake.server_address[1]}")
        self.addCleanup(self.p.close)

    def ask(self, on_loop):
        """Send one request; on_loop(call number) is called at each LOOP event. Returns (answer, events)."""
        seen, done = [], threading.Event()

        def watch():
            while not done.is_set():
                for e in self.p.pop_events():
                    seen.append(e)
                    if e.startswith("LOOP: "):
                        on_loop(self.p.calls)
                time.sleep(0.01)
        t = threading.Thread(target=watch, daemon=True)
        t.start()
        req = urllib.request.Request(self.p.url + "/v1/chat/completions", method="POST", data=json.dumps(
            {"stream": True, "messages": [{"role": "user", "content": "opgave"}]}).encode())
        text = ""
        with urllib.request.urlopen(req, timeout=20) as r:
            for line in r.read().decode("utf-8").splitlines():
                if line.startswith("data: {"):
                    d = json.loads(line[6:])["choices"][0]["delta"]     # every event must be whole
                    text += d.get("reasoning_content") or d.get("content") or ""
        time.sleep(0.05)
        done.set()
        t.join()
        return text, seen + self.p.pop_events()

    def test_the_tip_reaches_the_model_in_the_same_answer(self):
        self.p.inject = lambda: "\n[TIP: skriv filen]" if len(self.bodies) else None
        text, events = self.ask(self.p.restart)
        self.assertEqual(len(self.bodies), 2)
        self.assertEqual(self.bodies[0]["messages"][-1]["content"], "opgave")
        self.assertEqual(self.bodies[1]["messages"][-1]["content"], "opgave\n[TIP: skriv filen]")
        self.assertTrue(text.endswith("FÆRDIG"))
        self.assertLess(text.count(LOOP), 60)
        self.assertTrue(self.hung_up.wait(5))        # the model does not go on writing for nobody
        self.assertIn("RESTART: modelkald #1", events)

    def test_also_with_a_connection_that_stays_open(self):      # as Ollama does
        self.chunked = True
        self.test_the_tip_reaches_the_model_in_the_same_answer()

    def test_a_side_call_that_ends_first_changes_nothing(self):   # dsh asks for a title while the worker's call runs
        self.p.inject = lambda: "tip" if self.bodies else None
        def side():
            while not self.bodies:
                time.sleep(0.005)
            req = urllib.request.Request(self.p.url + "/v1/chat/completions", method="POST", data=json.dumps(
                {"stream": True, "messages": [{"role": "user", "content": "titel"}]}).encode())
            urllib.request.urlopen(req, timeout=10).read()
        t = threading.Thread(target=side)
        def restart(_):
            t.join()
            self.p.restart(1)
        t.start()
        self.assertTrue(self.ask(restart)[0].endswith("FÆRDIG"))
        self.assertEqual(len(self.bodies), 2)

    def test_not_without_a_tip_or_for_another_call(self):
        self.p.inject = lambda: None
        self.assertTrue(self.ask(self.p.restart)[0].endswith("FÆRDIG"))
        self.assertEqual(len(self.bodies), 1)
        self.bodies.clear()
        self.p.inject = lambda: "tip"
        self.ask(lambda n: self.p.restart(n - 1))
        self.assertEqual(len(self.bodies), 1)
        self.p.restart(self.p.calls)                 # the call is over: nothing happens
        self.assertEqual(len(self.bodies), 1)

    def test_not_when_a_tool_call_is_under_way(self):
        self.tool_first, self.p.inject = True, lambda: "tip"
        self.ask(self.p.restart)
        self.assertEqual(len(self.bodies), 1)

    def test_at_most_two_restarts(self):
        self.loops, self.p.inject = 9, lambda: "tip"
        self.ask(self.p.restart)
        self.assertEqual(len(self.bodies), 1 + liveproxy.RESTARTS_MAX)


if __name__ == "__main__":
    unittest.main()
