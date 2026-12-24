"""A cloud call that goes silent in the middle: asked again inside the same answer, or ended so the worker tries again."""
import json, sys, threading, time, unittest, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import liveproxy
from tests.test_liveproxy_restart import sse

TOOL = sse(tool_calls=[{"index": 0, "function": {"name": "write", "arguments": "{"}}])
DONE = sse(content="FÆRDIG") + sse(finish="stop") + b"data: [DONE]\n\n"


class StallTest(unittest.TestCase):
    def setUp(self):
        self.bodies, self.first, self.silent, self.comments, self.keep_open = [], b"", 1, False, False
        self.free, test = threading.Event(), self

        class Fake(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_POST(self):
                test.bodies.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                silent = len(test.bodies) <= test.silent
                self.close_connection = True
                if silent and test.first is None:       # not even a status line
                    test.free.wait(15)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                if not test.keep_open:
                    self.send_header("Connection", "close")
                self.end_headers()
                try:
                    if silent:
                        self.wfile.write(test.first)
                        self.wfile.flush()
                        end = time.time() + 15
                        while time.time() < end and not test.free.wait(0.05):
                            if test.comments:
                                self.wfile.write(b": keep-alive\n\n")
                                self.wfile.flush()
                        return
                    self.wfile.write(DONE)
                except OSError:
                    pass

        fake = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        fake.daemon_threads = True
        threading.Thread(target=fake.serve_forever, daemon=True).start()
        self.addCleanup(fake.server_close)
        self.addCleanup(fake.shutdown)
        self.addCleanup(self.free.set)
        self.p = liveproxy.LiveProxy(f"http://127.0.0.1:{fake.server_address[1]}")
        self.p.stall_s = 0.4
        self.addCleanup(self.p.close)

    def ask(self, stream=True):
        """(text, error) of one answer, as the worker gets them."""
        req = urllib.request.Request(self.p.url + "/v1/chat/completions", method="POST", data=json.dumps(
            {"stream": stream, "messages": [{"role": "user", "content": "opgave"}]}).encode())
        text, error, t0 = "", "", time.time()
        with urllib.request.urlopen(req, timeout=10) as r:
            for line in r.read().decode("utf-8").splitlines():
                if line.startswith("data: {"):
                    d = json.loads(line[6:])
                    error = error or (d.get("error") or {}).get("message", "")
                    delta = d["choices"][0]["delta"] if d.get("choices") else {}
                    text += delta.get("reasoning_content") or delta.get("content") or ""
        self.assertLess(time.time() - t0, 8)
        return text, error

    def test_silence_in_the_middle_is_asked_again(self):
        for self.keep_open in (False, True):
            with self.subTest(keep_open=self.keep_open):
                self.bodies.clear()
                self.p.reset()
                self.first = sse(reasoning_content="Hmm. ")
                self.assertEqual(self.ask(), ("Hmm. FÆRDIG", ""))
                self.assertEqual([b["messages"][-1]["content"] for b in self.bodies], ["opgave"] * 2)
                self.assertTrue(any(e.startswith("STALL: modelkald #1") and "spørger igen" in e for e in self.p.pop_events()))
                self.assertEqual(self.p.stalls, 0)      # it answered in the end

    def test_silence_before_the_first_word(self):
        for self.first in (None, b""):
            with self.subTest(first=self.first):
                self.bodies.clear()
                self.assertEqual(self.ask(), ("FÆRDIG", ""))

    def test_comments_from_the_server_are_not_an_answer(self):
        self.comments = True
        self.assertEqual(self.ask(), ("FÆRDIG", ""))

    def test_it_counts_the_times_in_a_row(self):
        self.silent, seen = 3, []
        t = threading.Thread(target=lambda: seen.append(self.ask()), daemon=True)
        t.start()
        end = time.time() + 5
        while self.p.stalls < 2 and time.time() < end:
            time.sleep(0.01)
        self.assertGreaterEqual(self.p.stalls, 2)
        t.join(8)
        self.assertEqual(seen, [("FÆRDIG", "")])

    def test_half_a_tool_call_ends_with_an_error(self):       # the worker has a part of it, so dsh must ask again itself
        self.first = TOOL
        text, error = self.ask()
        self.assertIn("connection timed out", error)
        self.assertEqual((len(self.bodies), self.p.stalls, self.p.active), (1, 1, False))

    def test_half_a_line_never_reached_the_worker_so_it_is_asked_again(self):
        self.first = sse(content="x")[:20]
        self.assertEqual(self.ask(), ("FÆRDIG", ""))
        self.assertEqual(len(self.bodies), 2)

    def test_half_an_event_ends_with_an_error(self):
        self.first = sse(content="x")[:-1]     # the line is whole, the empty line after it is missing
        req = urllib.request.Request(self.p.url + "/v1/chat/completions", method="POST", data=json.dumps(
            {"stream": True, "messages": [{"role": "user", "content": "opgave"}]}).encode())
        with urllib.request.urlopen(req, timeout=10) as r:
            events = r.read().split(b"\n\n")
        self.assertIn("error", json.loads(events[1][6:]))

    def test_a_whole_answer_that_is_not_closed_is_just_over(self):
        self.first = sse(content="alt") + sse(finish="stop")
        self.assertEqual(self.ask(), ("alt", ""))
        self.assertEqual((len(self.bodies), self.p.pop_events()), (1, []))

    def test_without_streaming_the_worker_gets_an_error(self):
        self.first = None
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.ask(stream=False)
        self.assertEqual(e.exception.code, 502)

    def test_off_for_a_local_model(self):
        self.assertEqual(liveproxy.LiveProxy("http://127.0.0.1:9").stall_s, 0)
        self.p.stall_s = 0
        self.first = sse(content="a")
        threading.Timer(1.2, self.free.set).start()
        self.assertEqual(self.ask(), ("a", ""))
        self.assertEqual(len(self.bodies), 1)


if __name__ == "__main__":
    unittest.main()
