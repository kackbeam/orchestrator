"""The free Gemini tier allows few calls a minute: the live proxy waits for room, so the worker does not stop on a 429."""
import json, sys, threading, time, unittest, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import liveproxy
import orchestrator as o
from tests.test_liveproxy_restart import sse


def refusal(quota="GenerateRequestsPerMinutePerProjectPerModel-FreeTier", value="15", delay="15s"):
    return json.dumps([{"error": {"code": 429, "message": "You exceeded your current quota.", "status": "RESOURCE_EXHAUSTED", "details": [
        {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [
            {"quotaMetric": "generate_content_free_tier_requests", "quotaId": quota,
             "quotaDimensions": {"location": "global", "model": "gemini-3.1-flash-lite"}, "quotaValue": value}]},
        {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay}]}}])


class RefusalTest(unittest.TestCase):
    def test_learns_the_wait_and_the_limit(self):
        self.assertEqual(o.gemini_refusal(429, refusal()), (16, 15))

    def test_a_token_limit_is_not_a_number_of_calls(self):
        wait, limit = o.gemini_refusal(429, refusal("GenerateContentInputTokensPerModelPerMinute-FreeTier", "250000"))
        self.assertEqual((wait, limit), (16, None))

    def test_the_limit_is_read_from_its_own_violation(self):
        d = json.loads(refusal())
        v = d[0]["error"]["details"][0]["violations"]
        v.insert(0, {"quotaId": "GenerateContentInputTokensPerModelPerMinute-FreeTier", "quotaValue": "250000"})
        self.assertEqual(o.gemini_refusal(429, json.dumps(d))[1], 15)
        v[1].pop("quotaValue")
        v.reverse()
        self.assertIsNone(o.gemini_refusal(429, json.dumps(d))[1])

    def test_waiting_does_not_help_against_the_day_limit(self):
        self.assertIsNone(o.gemini_refusal(429, refusal("GenerateRequestsPerDayPerProjectPerModel-FreeTier"))[0])


class MinuteLimitTest(unittest.TestCase):
    def test_no_limit_until_the_provider_names_one(self):
        p = liveproxy.MinuteLimit(o.gemini_refusal)
        self.assertEqual({p.take() for _ in range(100)}, {0})

    def test_spreads_the_calls_after_the_first_refusal(self):
        now = [1000.0]
        with mock.patch.object(liveproxy, "time", mock.Mock(time=lambda: now[0])):
            p = liveproxy.MinuteLimit(o.gemini_refusal)
            for _ in range(16):   # one every 3 seconds, as a fast worker does; the 16th is refused
                self.assertEqual(p.take(), 0)
                now[0] += 3
            self.assertEqual(p.refused(429, refusal()), 16)
            self.assertGreaterEqual(p.take(), 16)
            sent = []
            for _ in range(3000):
                if p.take() == 0:
                    sent.append(now[0])
                now[0] += 0.1
        self.assertGreater(len(sent), 40)
        for t in sent:
            self.assertLessEqual(sum(t <= x < t + 60 for x in sent), 14)


class ProxyTest(unittest.TestCase):
    def setUp(self):
        self.answers, self.seen, test = [], [], self

        class Fake(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                test.seen.append(time.time())
                bad = test.answers.pop(0) if test.answers else None
                body = bad.encode() if bad else sse(content="FÆRDIG") + sse(finish="stop") + b"data: [DONE]\n\n"
                self.send_response(429 if bad else 200)
                self.send_header("Content-Type", "application/json" if bad else "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        fake = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        fake.daemon_threads = True
        threading.Thread(target=fake.serve_forever, daemon=True).start()
        self.addCleanup(fake.server_close)
        self.addCleanup(fake.shutdown)
        self.p = liveproxy.LiveProxy(f"http://127.0.0.1:{fake.server_address[1]}")
        self.addCleanup(self.p.close)
        self.wait = 0.7
        self.p.pace = liveproxy.MinuteLimit(lambda status, text: (None if "PerDay" in text else self.wait, 15))

    def ask(self, timeout=10):
        req = urllib.request.Request(self.p.url + "/v1/chat/completions", method="POST", data=json.dumps(
            {"stream": True, "messages": [{"role": "user", "content": "opgave"}]}).encode())
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8")

    def test_a_refused_call_is_sent_again_and_the_worker_never_sees_it(self):
        self.p.stall_s = 0.3   # the pause must not look like a model that has gone silent
        self.answers = [refusal()]
        text = self.ask()
        self.assertIn(json.dumps("FÆRDIG"), text)
        self.assertNotIn("429", text)
        self.assertEqual(len(self.seen), 2)
        self.assertGreaterEqual(self.seen[1] - self.seen[0], 0.6)
        self.assertEqual(self.p.pace.limit, 14)
        events = self.p.pop_events()
        self.assertEqual([e.split(":")[0] for e in events], ["PAUSE"])
        self.assertIn("højst 14 kald i minuttet", events[0])
        self.assertLess(self.p.waits[0], 0.5)   # the pause is not counted as the model's own time

    def test_the_day_limit_goes_straight_to_the_worker(self):
        self.answers = [refusal("GenerateRequestsPerDayPerProjectPerModel-FreeTier")]
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.ask()
        self.assertEqual(e.exception.code, 429)
        self.assertIn("PerDay", e.exception.read().decode())
        self.assertEqual(len(self.seen), 1)

    def test_gives_up_when_every_call_is_refused(self):
        self.wait = 0.05
        self.answers = [refusal()] * 20
        self.p.pace.WINDOW = 0.01
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.ask()
        self.assertEqual(e.exception.code, 429)
        self.assertEqual(len(self.seen), liveproxy.PACE_TRIES + 1)

    def test_a_call_the_worker_has_left_is_not_sent(self):
        self.p.pace.until = time.time() + 1.2
        with mock.patch.object(liveproxy, "KEEPALIVE_S", 0.2), self.assertRaises(OSError):
            self.ask(timeout=0.1)   # hangs up while the proxy waits for room
        time.sleep(1.8)
        self.assertEqual(self.seen, [])

    def test_other_providers_are_not_touched(self):
        self.p.pace = None
        self.answers = [refusal()]
        with self.assertRaises(urllib.error.HTTPError):
            self.ask()
        self.assertEqual(len(self.seen), 1)


if __name__ == "__main__":
    unittest.main()
