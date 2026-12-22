"""Google Gemini as planner, cloud worker and test reviewer. No network and no real key: a small server on
this machine answers as Gemini's OpenAI-compatible API does.
Run: python -m unittest tests.test_gemini
"""
import contextlib
import io
import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import liveproxy  # noqa: E402
import orch_common as common  # noqa: E402
import orchestrator as o  # noqa: E402
import webview  # noqa: E402
from tests.test_cloud_worker_provider import ENV_KEYS, PATCH  # noqa: E402

SCHEMA = {"type": "object", "required": ["title"], "properties": {"title": {"type": "string"}}}
MINUTE = [{"error": {"code": 429, "message": "You exceeded your current quota. " + "x" * 600 + " Please retry in 7.4s.",
                     "details": [{"quotaId": "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"},
                                 {"retryDelay": "7s"}]}}]
DAY = [{"error": {"code": 429, "message": "You exceeded your current quota. " + "x" * 600 + " Please retry in 7.4s.",
                  "details": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}, {"retryDelay": "7s"}]}}]


def env(**kv):
    base = {k: "" for k in (*ENV_KEYS, "GEMINI_API_KEY", "ORCH_GEMINI_PLANNER_MODEL", "ORCH_TEST_REVIEW_GEMINI_MODEL",
                            "ORCH_TEST_REVIEWER", "ORCH_NO_FALLBACK")}
    return mock.patch.dict(os.environ, {**base, **kv}, clear=False)


@contextlib.contextmanager
def server(*answers):
    """Gives the answers in turn: a text is the model's reply, (code, object) an error. Yields (url, requests)."""
    seen, left = [], list(answers)

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            seen.append((self.path, self.headers.get("Authorization"),
                         json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            a = left.pop(0)
            code, body = a if isinstance(a, tuple) else (200, {
                "choices": [{"message": {"content": a}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5}})
            b = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{s.server_address[1]}/v1beta/openai", seen
    finally:
        s.shutdown()
        s.server_close()


class ConfigTest(unittest.TestCase):
    def test_own_key_address_and_default_model(self):
        with env(GEMINI_API_KEY="g-test", NVIDIA_API_KEY="nvapi-x", DEEPSEEK_API_KEY="sk-abc"):
            cfg = common.cloud_config("gemini")
        self.assertEqual((cfg["key"], cfg["key_env"], cfg["label"]), ("g-test", "GEMINI_API_KEY", "Gemini"))
        self.assertEqual(cfg["base_url"], "https://generativelanguage.googleapis.com/v1beta/openai")
        self.assertEqual((cfg["cloud_model"], cfg["max_tokens"]), ("gemini-3.8-flash", 65536))

    def test_another_providers_saved_model_is_not_sent(self):
        nv = common.CLOUD_MODELS["nvidia"][0]
        for provider, saved, want in (("gemini", nv, "gemini-3.8-flash"), ("gemini", "deepseek-flash", "gemini-3.8-flash"),
                                      ("gemini", "gemini-helium", "gemini-helium"), ("deepseek", "gemini-helium", ""),
                                      ("deepseek", "deepseek-v4-pro", "deepseek-v4-pro"),
                                      ("nvidia", "gemini-helium", common.CLOUD_PRESETS["nvidia"]["model"]),
                                      ("nvidia", "new/model", "new/model")):
            with env(ORCH_CLOUD_MODEL=saved):
                self.assertEqual(common.cloud_config(provider)["cloud_model"], want, (provider, saved))

    def test_worker_overlay_reads_the_key_from_the_environment(self):
        with env(GEMINI_API_KEY="g-secret"):
            cfg = common.cloud_config("gemini")
            text = liveproxy.make_cloud_patch(PATCH, "http://127.0.0.1:1/v1beta/openai", cfg["cloud_model"], 60, 262144, "off",
                                              key_env=cfg["key_env"], display_name=cfg["label"])
        self.assertIn("apiKeyEnv: GEMINI_API_KEY", text)
        self.assertIn("- id: gemini-3.8-flash", text)
        self.assertNotIn("g-secret", text)

    def test_tests_do_not_get_the_key(self):
        with env(GEMINI_API_KEY="g-test"), mock.patch.dict(os.environ, {"ORCH_TEST_KEYS": ""}):
            self.assertNotIn("GEMINI_API_KEY", o.env_without_keys())

    def test_free_in_the_pool_and_costs_nothing(self):
        pool = common.parse_cloud_pool('[{"provider": "deepseek", "model": "deepseek-flash"}, {"provider": "gemini", "model": "gemini-3.8-flash"}]')
        with mock.patch.object(o, "cloud_pool", return_value=pool), mock.patch.object(o, "CLOUD_HEALTH", {}), \
                mock.patch.object(o, "bench_score", return_value=90):
            pick, _ = o.pick_cloud()
        self.assertEqual(pick[:2], ("gemini", "gemini-3.8-flash"))
        self.assertIn("gratis", pick[2])
        self.assertEqual(o.cloud_price("gemini-3.8-flash", 10**6, 0, 10**6, "gemini"), 0.0)

    def test_page_accepts_the_settings(self):
        s = {"planner": "gemini", "gemini_planner_model": "gemini-helium", "cloud_provider": "gemini",
             "cloud_model": "gemini-3.8-flash", "test_reviewer": "gemini", "test_review_gemini_model": "gemini-3.6-flash"}
        ok, err = webview.clean_settings(s)
        self.assertIsNone(err)
        self.assertEqual({k: ok[k] for k in s}, s)
        for k in ("gemini_planner_model", "test_review_gemini_model"):
            self.assertIn(k, o.SETTINGS_ENV)


class CallTest(unittest.TestCase):
    def run_planner(self, *answers):
        """(result or error, requests, pauses)"""
        with server(*answers) as (url, seen), env(GEMINI_API_KEY="g-test", ORCH_CLOUD_BASE_URL=url), \
                mock.patch.object(o, "planner_live_on", return_value=False), mock.patch.object(o.time, "sleep") as sleep, \
                contextlib.redirect_stdout(io.StringIO()) as out:
            try:
                r = o.GeminiPlanner().call("s", "u", SCHEMA)
            except RuntimeError as e:
                r = e
        self.assertNotIn("g-test", out.getvalue())
        return r, seen, [c.args[0] for c in sleep.call_args_list]

    def test_planner_asks_gemini(self):
        r, seen, _ = self.run_planner('```json\n{"title": "M1"}\n```')
        self.assertEqual(r["title"], "M1")
        path, auth, body = seen[0]
        self.assertEqual((path, auth, body["model"]), ("/v1beta/openai/chat/completions", "Bearer g-test", "gemini-3.8-flash"))

    def test_waits_as_long_as_google_asks_at_the_minute_limit(self):
        r, seen, pauses = self.run_planner((429, MINUTE), '{"title": "M1"}')
        self.assertEqual((r["title"], len(seen), pauses), ("M1", 2, [8]))

    def test_gives_up_when_the_limit_stays(self):
        n = o.GeminiPlanner.WAITS
        r, seen, pauses = self.run_planner(*[(429, MINUTE)] * (n + 1))
        self.assertIsInstance(r, RuntimeError)
        self.assertEqual((len(seen), len(pauses)), (n + 1, n))

    def test_does_not_wait_for_the_day_limit_or_a_bad_key(self):
        for a in ((429, DAY), (400, [{"error": {"code": 400, "message": "API key not valid"}}])):
            r, seen, pauses = self.run_planner(a)
            self.assertIsInstance(r, RuntimeError)
            self.assertEqual((len(seen), pauses), (1, []))

    def test_missing_key_stops_with_its_name(self):
        with env(), mock.patch.object(common, "load_user_env"), self.assertRaises(SystemExit) as e:
            o.GeminiPlanner()
        self.assertIn("GEMINI_API_KEY", str(e.exception))

    def test_reviewer_falls_back_to_deepseek(self):
        backup = mock.Mock()
        with server((429, DAY)) as (url, seen), env(GEMINI_API_KEY="g-test", ORCH_CLOUD_BASE_URL=url, ORCH_TEST_REVIEWER="gemini"), \
                mock.patch.multiple(o, REVIEWER=backup, TEST_REVIEWER=None, REVIEW_TESTS=True), \
                mock.patch.object(o, "planner_live_on", return_value=False), contextlib.redirect_stdout(io.StringIO()):
            o.start_test_reviewer(True)
            self.assertIsInstance(o.TEST_REVIEWER, o.GeminiReviewer)
            r = o.TEST_REVIEWER.review(None, "test", "s", "u", SCHEMA)
        self.assertEqual(len(seen), 1)
        self.assertIs(r, backup.review.return_value)


if __name__ == "__main__":
    unittest.main()
