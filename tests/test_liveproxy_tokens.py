"""The live proxy's token count: estimated from the text, not one per streamed piece,
and replaced by the model's own count (usage.completion_tokens) when the stream has one."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import liveproxy  # noqa: E402


def sse(obj):
    return ("data: " + json.dumps(obj) + "\n\n").encode()


def delta(**d):
    return {"choices": [{"delta": d}]}


class TokenCountTest(unittest.TestCase):
    def setUp(self):
        self.p = liveproxy.LiveProxy("http://127.0.0.1:9")
        self.p.calls, self.p.active = 1, True

    def tearDown(self):
        self.p.server.shutdown()
        self.p.server.server_close()

    def test_big_cloud_piece_counts_many_tokens(self):
        # One piece with 400 characters (as NVIDIA/DeepSeek may send) is ~100 tokens, not 1.
        self.p._parse_sse(b"", sse(delta(content="x" * 400)))
        self.assertEqual(self.p.tokens, 100)

    def test_small_ollama_pieces_count_one_each(self):
        buf = b""
        for word in (" the", " cat", " sat", "!"):
            buf = self.p._parse_sse(buf, sse(delta(content=word)))
        self.assertEqual(self.p.tokens, 4)

    def test_tool_call_arguments_are_estimated(self):
        args = json.dumps({"path": "a.py", "content": "print('hej')\n" * 40})
        self.p._parse_sse(b"", sse(delta(tool_calls=[{"function": {"name": "write", "arguments": args}}])))
        self.assertGreater(self.p.tokens, 100)

    def test_usage_is_remembered(self):
        self.p._parse_sse(b"", sse(delta(content="abc")) + sse({"choices": [], "usage": {"completion_tokens": 321}}))
        self.assertEqual(self.p.usage_tokens, 321)

    def test_split_line_across_chunks(self):
        raw = sse(delta(content="y" * 80))
        buf = self.p._parse_sse(b"", raw[:15])
        self.assertEqual(self.p.tokens, 0)
        self.p._parse_sse(buf, raw[15:])
        self.assertEqual(self.p.tokens, 20)


class EndToEndTest(unittest.TestCase):
    """A fake OpenAI-style server streams big pieces plus a usage chunk through the proxy."""

    def test_final_line_uses_model_count(self):
        import tempfile
        import threading
        import time
        import urllib.request
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class Fake(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *a):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for _ in range(3):
                    self.wfile.write(sse(delta(content="z" * 200)))
                    self.wfile.flush()
                    time.sleep(0.4)
                self.wfile.write(sse({"choices": [], "usage": {"completion_tokens": 777}}))
                self.wfile.write(b"data: [DONE]\n\n")

        fake = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=fake.serve_forever, daemon=True).start()
        p = liveproxy.LiveProxy(f"http://127.0.0.1:{fake.server_address[1]}")
        with tempfile.TemporaryDirectory() as d:
            log = os.path.join(d, "live.txt")
            p.reset(log)
            try:
                body = json.dumps({"model": "m", "stream": True, "messages": []}).encode()
                req = urllib.request.Request(p.url + "/v1/chat/completions", body,
                                             {"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=20) as r:
                    r.read()
                for _ in range(50):   # the proxy writes the final line just after the stream ends
                    with open(log, encoding="utf-8") as f:
                        text = f.read()
                    if "slut" in text:
                        break
                    time.sleep(0.1)
            finally:
                p.server.shutdown()
                p.server.server_close()
                fake.shutdown()
                fake.server_close()
        self.assertIn("slut: 777 tokens", text)
        self.assertEqual(p.total_tokens, 777)
        # The stream lasted under MIN_RATE_S: no tok/s, rather than a far too high one.
        self.assertNotIn("tok/s", text.split("slut:")[-1])


class RateThresholdTest(unittest.TestCase):
    """tok/s only after MIN_RATE_S seconds of generation."""

    def setUp(self):
        self.p = liveproxy.LiveProxy("http://127.0.0.1:9")
        self.p.calls, self.p.active = 1, True

    def tearDown(self):
        self.p.server.shutdown()
        self.p.server.server_close()

    def test_short_generation_shows_no_rate(self):
        import time
        now = time.time()
        self.p.tokens, self.p.first_token, self.p.last_token = 300, now - 0.8, now
        line = self.p.status()
        self.assertIn("300 tokens", line)
        self.assertNotIn("tok/s", line)

    def test_long_generation_shows_rate(self):
        import time
        now = time.time()
        self.p.tokens, self.p.first_token, self.p.last_token = 2000, now - 10, now
        self.assertIn("(200 tok/s)", self.p.status())


if __name__ == "__main__":
    unittest.main()
