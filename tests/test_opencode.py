"""OpenCode Go as planner, cloud worker and reviewer. No network and no real key: a small server on this machine
answers as OpenCode does, and refuses what it refuses (a call without a session id, or from an unnamed program).
Run: python -m unittest tests.test_opencode
"""
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import liveproxy  # noqa: E402
import orch_common as common  # noqa: E402
import orchestrator as o  # noqa: E402
import webview  # noqa: E402
from tests.test_cloud_worker_provider import ENV_KEYS  # noqa: E402
from tests import test_worker_effort  # noqa: E402  (the module: an imported test class would run here too)

SCHEMA = {"type": "object", "required": ["title"], "properties": {"title": {"type": "string"}}}
GO = common.CLOUD_MODELS["opencode"]
LIMIT = (429, {"type": "error", "error": {"type": "GoUsageLimitError", "message": "5-hour usage limit reached."}})
ENDED = (403, {"type": "error", "error": {"type": "EntitlementError", "message": "OpenCode Go subscription required."}})


def env(**kv):
    base = {k: "" for k in (*ENV_KEYS, "OPENCODE_GO_API_KEY", "ORCH_OPENCODE_PLANNER_MODEL", "ORCH_TEST_REVIEW_OPENCODE_MODEL",
                            "ORCH_TEST_REVIEWER", "ORCH_NO_FALLBACK")}
    return mock.patch.dict(os.environ, {**base, **kv}, clear=False)


@contextlib.contextmanager
def server(*answers):
    """Gives the answers in turn (the last one again and again): a text is the model's reply, (code, object) an error.
    Yields (url, [(headers, body)])."""
    seen, left = [], list(answers)

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            head = {k.lower(): v for k, v in self.headers.items()}
            seen.append((head, body))
            if not head.get("x-opencode-session"):
                code, out = 400, {"type": "error", "error": {"type": "MissingSessionID"}}
            elif re.match(r"python|openai", head.get("user-agent") or "python", re.I):
                code, out = 403, "error code: 1010"
            else:
                a = left.pop(0) if len(left) > 1 else left[0]
                code, out = a if isinstance(a, tuple) else (200, {
                    "choices": [{"message": {"content": a}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5}})
            b = json.dumps(out).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{s.server_address[1]}/inference/go/openai/v1", seen
    finally:
        s.shutdown()
        s.server_close()


class ConfigTest(unittest.TestCase):
    def test_own_key_address_and_default_model(self):
        with env(OPENCODE_GO_API_KEY="go-test", DEEPSEEK_API_KEY="sk-abc"):
            cfg = common.cloud_config("opencode")
        self.assertEqual((cfg["key"], cfg["key_env"], cfg["label"]), ("go-test", "OPENCODE_GO_API_KEY", "OpenCode Go"))
        self.assertEqual(cfg["base_url"], "https://opencode.ai/inference/go/openai/v1")
        self.assertEqual((cfg["cloud_model"], cfg["planner_model"]), ("deepseek-v4.1-flash", "deepseek-v4.1-flash"))

    def test_its_deepseek_is_not_mixed_up_with_deepseeks_own(self):
        for provider, saved, want in (("opencode", "deepseek-flash", "deepseek-v4.1-flash"), ("opencode", "deepseek-v4-pro", "deepseek-v4.1-flash"),
                                      ("opencode", "gemini-helium", "deepseek-v4.1-flash"), ("opencode", "glm-5.3", "glm-5.3"),
                                      ("deepseek", "deepseek-v4.1-flash", ""), ("deepseek", "glm-5.3", ""),
                                      ("nvidia", "deepseek-v4.1-flash", common.CLOUD_PRESETS["nvidia"]["model"])):
            with env(ORCH_CLOUD_MODEL=saved):
                self.assertEqual(common.cloud_config(provider)["cloud_model"], want, (provider, saved))
        for p, models in common.CLOUD_MODELS.items():
            self.assertEqual({common.model_provider(m) for m in models}, {p})

    def test_only_opencode_gets_the_headers(self):
        for p in ("deepseek", "nvidia", "gemini", "other"):
            self.assertEqual(common.provider_headers(p, "x"), {})
        a, b = common.provider_headers("opencode"), common.provider_headers("opencode")
        self.assertNotEqual(a["x-opencode-session"], b["x-opencode-session"])
        self.assertEqual(common.provider_headers("opencode", "abc")["x-opencode-session"], "ses_abc")

    def test_tests_do_not_get_the_key(self):
        with env(OPENCODE_GO_API_KEY="go-test"), mock.patch.dict(os.environ, {"ORCH_TEST_KEYS": ""}):
            self.assertNotIn("OPENCODE_GO_API_KEY", o.env_without_keys())

    def test_comes_before_paid_deepseek_in_the_pool(self):
        pool = common.parse_cloud_pool('[{"provider": "deepseek", "model": "deepseek-flash"}, {"provider": "opencode", "model": "glm-5.3"}]')
        with mock.patch.object(o, "cloud_pool", return_value=pool), mock.patch.object(o, "CLOUD_HEALTH", {}), \
                mock.patch.object(o, "bench_score", return_value=90):
            pick, _ = o.pick_cloud()
        self.assertEqual(pick[:2], ("opencode", "glm-5.3"))
        self.assertIn("Go-abonnementet", pick[2])
        self.assertEqual(o.price_text(o.cloud_price("glm-5.3", 10**6, 0, 10**6, "opencode"), "opencode"), "på Go-abonnementet")

    def test_page_accepts_the_settings(self):
        s = {"planner": "opencode", "opencode_planner_model": "glm-5.3", "cloud_provider": "opencode", "cloud_model": GO[0],
             "test_reviewer": "opencode", "test_review_opencode_model": GO[1], "milestone_reviewer": "opencode:glm-5.3"}
        ok, err = webview.clean_settings(s)
        self.assertIsNone(err)
        self.assertEqual({k: ok[k] for k in s}, s)
        for k in ("opencode_planner_model", "test_review_opencode_model"):
            self.assertIn(k, o.SETTINGS_ENV)

    @unittest.skipUnless(shutil.which("node"), "node mangler")
    def test_page_knows_the_same_model_names(self):
        src = Path(webview.__file__).read_text(encoding="utf-8")
        fn = re.search(r"^function isGo\(.*?^}", src, re.S | re.M).group(0)
        others = [m for p, ms in common.CLOUD_MODELS.items() if p != "opencode" for m in ms] + ["qwen4-35b-64k", ""]
        r = subprocess.run(["node", "-"], input=f"{fn}\nconsole.log(JSON.stringify([{json.dumps(GO)}.map(isGo), {json.dumps(others)}.map(isGo)]))",
                           capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(json.loads(r.stdout), [[True] * len(GO), [False] * len(others)], r.stderr)


class CallTest(unittest.TestCase):
    def run_planner(self, *answers, calls=1, budget=False, **kv):
        """(results or the error, requests, DeepSeek's stand-in, pushes)"""
        backup = mock.Mock(last_usage={"prompt_tokens": 1}, context={"used": 1})
        backup.call.return_value = {"title": "from DeepSeek"}
        with server(*answers) as (url, seen), env(**{"OPENCODE_GO_API_KEY": "go-test", "DEEPSEEK_API_KEY": "sk-abc", "ORCH_CLOUD_BASE_URL": url, **kv}), \
                mock.patch.object(o, "planner_live_on", return_value=False), mock.patch.object(o, "DeepSeekPlanner", return_value=backup), \
                mock.patch.object(o, "notify") as push, mock.patch.object(o, "over_budget", return_value=budget), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            p = o.OpenCodePlanner()
            try:
                r = [p.call("s", "u", SCHEMA)["title"] for _ in range(calls)]
            except RuntimeError as e:
                r = e
        self.assertNotIn("go-test", out.getvalue())
        return r, seen, backup, push

    def test_planner_names_itself_and_the_conversation(self):
        r, seen, *_ = self.run_planner("no json", '{"title": "M1"}', calls=2)
        self.assertEqual(r, ["M1", "M1"])
        self.assertEqual({h["authorization"] for h, _ in seen}, {"Bearer go-test"})
        self.assertEqual({b["model"] for _, b in seen}, {"deepseek-v4.1-flash"})
        ids = [h["x-opencode-session"] for h, _ in seen]
        self.assertEqual(len(ids), 3)
        self.assertEqual(ids[0], ids[1])       # the second try belongs to the same conversation
        self.assertNotEqual(ids[1], ids[2])    # the next plan does not

    def test_the_model_test_gets_the_speed(self):
        def answer(text, **usage):
            return 200, {"choices": [{"message": {"content": text}, "finish_reason": "stop"}], "usage": usage}
        import bench
        plan = json.dumps({k: "x" for k in o.PLAN_SCHEMA["required"]})
        with server(answer("no json", prompt_tokens=10, completion_tokens=30),   # the second try counts too
                    answer(plan, prompt_tokens=10, completion_tokens=20, total_tokens=100)) as (url, _), \
                env(OPENCODE_GO_API_KEY="go-test", ORCH_CLOUD_BASE_URL=url), mock.patch.object(bench, "o", o), \
                mock.patch.object(o, "planner_live_on", return_value=False), mock.patch.object(bench, "time", mock.Mock(time=mock.Mock(side_effect=[0, 60]))), \
                contextlib.redirect_stdout(io.StringIO()):
            info = bench.call_planner("opencode", "", "s", "u")[1]
        self.assertEqual((info["tokens"], info["tps"]), (120, 2.0))   # 30 + 90: thinking left out of completion_tokens

    def test_deepseek_plans_while_the_limit_is_reached(self):
        for refusal in (LIMIT, ENDED):
            r, seen, backup, push = self.run_planner(refusal, refusal, '{"title": "M1"}', calls=3)
            self.assertEqual(r, ["from DeepSeek", "from DeepSeek", "M1"])   # OpenCode is asked first each time
            self.assertEqual((len(seen), backup.call.call_count, push.call_count), (3, 2, 1))

    def test_deepseek_does_not_plan_when_it_must_not_or_for_other_errors(self):
        for answer, kw in ((LIMIT, {"ORCH_NO_FALLBACK": "1"}), (LIMIT, {"budget": True}), (LIMIT, {"DEEPSEEK_API_KEY": ""}),
                           ((500, {"error": "down"}), {})):
            with mock.patch.object(common, "load_user_env"):
                r, _, backup, _ = self.run_planner(answer, **kw)
            self.assertIsInstance(r, RuntimeError, (answer, kw))
            backup.call.assert_not_called()

    def test_missing_key_stops_with_its_name(self):
        with env(), mock.patch.object(common, "load_user_env"), self.assertRaises(SystemExit) as e:
            o.OpenCodePlanner()
        self.assertIn("OPENCODE_GO_API_KEY", str(e.exception))

    def test_reviewer_falls_back_to_deepseek(self):
        for answer in ('{"title": "fund"}', LIMIT):
            backup = mock.Mock()
            with server(answer) as (url, seen), env(OPENCODE_GO_API_KEY="go-test", ORCH_CLOUD_BASE_URL=url, ORCH_TEST_REVIEWER="opencode"), \
                    mock.patch.multiple(o, REVIEWER=backup, TEST_REVIEWER=None, REVIEW_TESTS=True, ledger=mock.DEFAULT), \
                    mock.patch.object(o, "norm_findings", side_effect=lambda d, s: d), \
                    mock.patch.object(o, "planner_live_on", return_value=False), contextlib.redirect_stdout(io.StringIO()) as out:
                o.start_test_reviewer(True)
                self.assertIsInstance(o.TEST_REVIEWER, o.OpenCodeReviewer)
                r = o.TEST_REVIEWER.review(None, "test", "s", "u", SCHEMA)
            self.assertIn("på Go-abonnementet", out.getvalue())
            self.assertEqual(len(seen), 1)
            if answer is LIMIT:
                self.assertIs(r, backup.review.return_value)
            else:
                self.assertEqual(r, {"title": "fund"})
                backup.review.assert_not_called()

    def quiet_review(self, *steps, silence=0.6):
        """A streamed review; steps: seconds to wait, or bytes to send. Returns (result, DeepSeek's stand-in, log)."""
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.end_headers()
                try:
                    for x in steps:
                        if isinstance(x, bytes):
                            self.wfile.write(x)
                            self.wfile.flush()
                        else:
                            time.sleep(x)
                except OSError:
                    pass   # the review has hung up
        s = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        self.addCleanup(s.server_close)
        self.addCleanup(s.shutdown)
        backup = mock.Mock()
        with tempfile.TemporaryDirectory() as d, env(OPENCODE_GO_API_KEY="go-test", ORCH_CLOUD_BASE_URL=f"http://127.0.0.1:{s.server_address[1]}/v1"), \
                mock.patch.multiple(o, REVIEWER=backup, PLANNER_LIVE_DIR=Path(d), ledger=mock.DEFAULT), \
                mock.patch.object(o, "planner_live_on", return_value=True), mock.patch.object(o.OpenCodeReviewer, "SILENCE", silence), \
                mock.patch.object(o, "norm_findings", side_effect=lambda d, s: d), contextlib.redirect_stdout(io.StringIO()) as out:
            return o.OpenCodeReviewer().review(None, "test", "s", "u", SCHEMA), backup, out.getvalue()

    def test_a_silent_review_goes_to_deepseek(self):
        for steps in ([3], [b": keepalive\n\n", 0.2] * 10):   # nothing at all; only signs of life from the server
            t = time.time()
            r, backup, log = self.quiet_review(*steps)
            self.assertIs(r, backup.review.return_value)
            self.assertIn("har ikke givet noget nyt", log)
            self.assertLess(time.time() - t, 2)

    def test_a_review_that_still_thinks_may_take_its_time(self):
        def ev(**d):
            return ("data: " + json.dumps({"choices": [{"delta": d}]}) + "\n\n").encode()
        r, backup, _ = self.quiet_review(*[ev(reasoning_content="hm "), 0.3] * 4, ev(content='{"title": "fund"}'), b"data: [DONE]\n\n")
        self.assertEqual(r, {"title": "fund"})
        backup.review.assert_not_called()

    def test_who_has_the_limit(self):
        self.assertEqual([c.SILENCE for c in (o.OpenCodeReviewer, o.NvidiaReviewer, o.GeminiReviewer, o.OpenCodePlanner, o.CloudReviewer)],
                         [o.STALL_S, o.STALL_S, 0, 0, 0])

    def test_the_probe_is_let_in(self):
        with server("ok") as (url, _), env(OPENCODE_GO_API_KEY="go-test", ORCH_CLOUD_BASE_URL=url):
            self.assertIsNone(o.probe_cloud("opencode", GO[0]))
        with server(LIMIT) as (url, _), env(OPENCODE_GO_API_KEY="go-test", ORCH_CLOUD_BASE_URL=url):
            self.assertRegex(o.probe_cloud("opencode", GO[0]), o.QUOTA_RE)


class WorkerTest(unittest.TestCase):
    """dsh sends neither header, so the live proxy must."""
    def ask(self, proxy, text, ua="OpenAI/JS 5.1"):
        body = {"model": GO[0], "messages": [{"role": "user", "content": text}]}
        req = urllib.request.Request(proxy.url + "/inference/go/openai/v1/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json", "User-Agent": ua, "Authorization": "Bearer k"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status

    def test_proxy_adds_the_headers_and_keeps_conversations_apart(self):
        with server("ok") as (url, seen):
            p = liveproxy.LiveProxy(url)
            self.addCleanup(p.close)
            with self.assertRaises(urllib.error.HTTPError) as e:
                self.ask(p, "a")
            e.exception.close()
            self.assertEqual(e.exception.code, 400)       # as OpenCode answers dsh without the proxy's help
            seen.clear()
            p.headers = lambda c: common.provider_headers("opencode", c)
            p.agents = [{"prompt": "find the file", "ident": "1", "ids": set(), "wish": "", "name": "A", "t0": 0.0, "calls": 0,
                         "tools": 0, "tokens": 0, "done": False, "title": "find"}]
            self.assertEqual([self.ask(p, t) for t in ("task", "task", "find the file")], [200] * 3)
            p.reset()
            self.ask(p, "task")
        ids = [h["x-opencode-session"] for h, _ in seen]
        self.assertEqual(ids[0], ids[1])
        self.assertEqual(len(set(ids)), 3, "the worker, its subagent and the next attempt are three conversations")
        self.assertEqual({h["user-agent"] for h, _ in seen}, {"orchestrator-coding-agent/1.0"})

    def start(self, provider, no_live):
        cfg = {"label": provider, "provider": provider, "key": "k", "key_env": "K", "base_url": "http://127.0.0.1:1/v1",
               "is_deepseek": False, "cloud_model": "m", "max_tokens": 1000, "worker_max_tokens": 1000}
        s = test_worker_effort.Start()
        self.addCleanup(s.doCleanups)
        return s.run_in_folder(lambda st: o.start_cloud(st, True), CLOUD_MODEL="", CLOUD_ONLY=True, WORKER_EFFORT="",
                               cloud_config=lambda *a: cfg, env={"ORCH_NO_LIVE": no_live})[1:]

    def test_worker_goes_through_the_proxy_also_without_the_live_view(self):
        for no_live in ("", "1"):
            proxy, text, _ = self.start("opencode", no_live)
            self.assertEqual(proxy.headers("c")["x-opencode-session"], "ses_c")
            self.assertIn(f"baseURL: {proxy.url}/v1", text)
        self.assertIsNone(self.start("gemini", "")[0].headers)
        self.assertIsNone(self.start("gemini", "1")[0])


class PriceTest(unittest.TestCase):
    def test_the_marks_follow_what_the_subscription_lasts_for(self):
        p = common.go_prices()
        self.assertEqual(set(p), set(GO), "a new Go model needs a line in GO_PRICES")
        by = lambda mark: {m for m, x in p.items() if x["mark"] == mark}
        self.assertEqual((by("low"), by("high")), ({"hy4-flash", "deepseek-v4.1-flash"}, {"kimi-k3.1-pro", "glm-5.3"}))
        self.assertGreater(min(p[m]["calls"] for m in by("low")), max(p[m]["calls"] for m in by("")))
        self.assertLess(max(p[m]["calls"] for m in by("high")), min(p[m]["calls"] for m in by("")))

    @unittest.skipUnless(shutil.which("node"), "node mangler")
    def test_the_page_shows_the_marks(self):
        src = Path(webview.__file__).read_text(encoding="utf-8")
        fn = re.search(r"^function priceTag\(.*?^}", src, re.S | re.M).group(0)
        o_ = {"go_prices": common.go_prices(), "cloud_models": common.CLOUD_MODELS}
        ask = [*GO, "deepseek-flash", "gemini-3.8-flash", "opus", ""]
        r = subprocess.run(["node", "-"], input=f"{fn}\nconst o = {json.dumps(o_)};\nconsole.log(JSON.stringify([{json.dumps(ask)}.map(m => priceTag(m, o, 'pr')), priceTag('glm-5.3', {{}}, 'pr')]))",
                           capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        tags, old = json.loads(r.stdout)
        self.assertEqual([re.sub("<.*?>", "", t) for t in tags],
                         ["billigst", "dyrest", "", "dyrest", "billigst", "", "koster kredit", "", "", ""])
        self.assertIn("$1,4 ind og $4,4 ud", tags[1])
        self.assertEqual(old, "")       # a web page that is newer than the server's answer


class UsageTest(unittest.TestCase):
    def usage(self, answer, key="go-test"):
        with mock.patch.object(webview, "_user_key", return_value=key), \
                mock.patch.object(webview, "_http_json", **({"side_effect": answer} if isinstance(answer, Exception) else {"return_value": answer})) as ask:
            return webview.go_usage(), ask

    def test_percent_and_full(self):
        part = lambda n, s="ok": {"status": s, "percent": n, "resetsAt": "2026-12-25T00:21:05.981Z"}
        r, ask = self.usage({"usage": {"rolling": part(12.4), "weekly": part(5), "monthly": part(2)}})
        self.assertEqual(r, {"h5": 12, "week": 5, "month": 2, "full": False})
        self.assertIn("User-Agent", ask.call_args.args[1])
        r, _ = self.usage({"usage": {"rolling": part(100, "rate-limited"), "weekly": part(50), "monthly": part(20)}})
        self.assertTrue(r["full"])

    def test_nothing_without_a_key_or_an_answer(self):
        r, ask = self.usage({}, key="")
        self.assertIsNone(r)
        ask.assert_not_called()
        for bad in ({}, {"usage": {"rolling": {}}}, OSError("down")):
            self.assertIsNone(self.usage(bad)[0])


if __name__ == "__main__":
    unittest.main()
