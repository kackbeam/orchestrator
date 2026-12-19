"""Tests for the shared cloud-provider config (DeepSeek default, NVIDIA NIM).

Uses a local http.server mock for the planner/reviewer; no network, no real keys.
Run: python -m unittest discover -s tests
"""
import datetime as real_dt
import json
import os
import sys
import tempfile
import threading
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.pop("ORCH_CHILD", None)
import orch_common as common  # noqa: E402
import orchestrator as o  # noqa: E402

CLOUD_ENV_KEYS = ("ORCH_CLOUD_PROVIDER", "ORCH_CLOUD_BASE_URL", "ORCH_CLOUD_API_KEY",
                  "ORCH_CLOUD_API_KEY_ENV", "ORCH_CLOUD_MODEL", "ORCH_DEEPSEEK_MODEL",
                  "ORCH_CLOUD_MAX_TOKENS", "ORCH_DEEPSEEK_MAX_TOKENS",
                  "NVIDIA_API_KEY", "DEEPSEEK_API_KEY", "ORCH_CLOUD_PRICES", "ORCH_NO_LIVE")
CLEAN = {k: "" for k in CLOUD_ENV_KEYS}

SAMPLE_PATCH = """- id: llm-pi-ai
  name: "@deepseek-ai/dsh-llm-pi-ai"
  config:
    providers:
      ollama:
        displayName: Ollama (local)
        apiKeyEnv: OLLAMA_API_KEY
        api: openai-completions
        baseURL: http://127.0.0.1:11434/v1
        models:
          - id: qwen4-35b-256k:latest
            contextWindow: 262144
            maxTokens: 32768
- id: agent-default-model
  name: "@deepseek-ai/dsh-agent-default-model"
  config:
    provider: ollama
    model: qwen4-35b-256k:latest
- id: compaction-basic
  name: "@deepseek-ai/dsh-compaction-basic"
  config:
    modelPolicies:
      - provider: ollama
        model: qwen4-35b-256k:latest
        headroomTokens: 40960
        maxTokens: 16384
        retainTokens: 32768
"""


def run_cfg(**env):
    """cloud_config() with a clean environment and no registry lookup."""
    e = dict(CLEAN)
    e.update(env)
    with mock.patch.dict(os.environ, e), mock.patch.object(common, "load_user_env"):
        return common.cloud_config()


class CloudConfigTest(unittest.TestCase):
    def test_deepseek_defaults_unchanged(self):
        cfg = run_cfg(DEEPSEEK_API_KEY="sk-test")
        self.assertEqual(cfg["provider"], "deepseek")
        self.assertEqual(cfg["label"], "DeepSeek")
        self.assertEqual(cfg["base_url"], "https://api.deepseek.com")
        self.assertEqual(cfg["key_env"], "DEEPSEEK_API_KEY")
        self.assertEqual(cfg["key"], "sk-test")
        self.assertTrue(cfg["is_deepseek"])
        self.assertEqual(cfg["planner_model"], "")
        self.assertEqual(cfg["cloud_model"], "")
        self.assertEqual(cfg["max_tokens"], 131072)

    def test_nvidia_preset(self):
        cfg = run_cfg(ORCH_CLOUD_PROVIDER="nvidia", NVIDIA_API_KEY="nvapi-test",
                      DEEPSEEK_API_KEY="sk-unused")
        self.assertEqual(cfg["provider"], "nvidia")
        self.assertEqual(cfg["label"], "NVIDIA")
        self.assertEqual(cfg["base_url"], "https://integrate.api.nvidia.com/v1")
        self.assertEqual(cfg["key_env"], "NVIDIA_API_KEY")
        self.assertEqual(cfg["key"], "nvapi-test")
        self.assertFalse(cfg["is_deepseek"])
        self.assertEqual(cfg["planner_model"], "qwen/qwen4-35b-a3b")
        self.assertEqual(cfg["cloud_model"], "qwen/qwen4-35b-a3b")
        self.assertEqual(cfg["max_tokens"], 65536)

    def test_nvidia_accepts_nvapi_key_and_deepseek_requires_sk(self):
        self.assertEqual(run_cfg(ORCH_CLOUD_PROVIDER="nvidia",
                                 NVIDIA_API_KEY="nvapi-abc")["key"], "nvapi-abc")
        self.assertEqual(run_cfg(ORCH_CLOUD_PROVIDER="nvidia",
                                 NVIDIA_API_KEY="anything")["key"], "anything")
        self.assertEqual(run_cfg(ORCH_CLOUD_PROVIDER="nvidia",
                                 NVIDIA_API_KEY="")["key"], "")
        # DeepSeek keeps the sk- rule: an nvapi key, or a missing key, is rejected.
        self.assertEqual(run_cfg(ORCH_CLOUD_PROVIDER="deepseek",
                                 DEEPSEEK_API_KEY="nvapi-abc")["key"], "")
        self.assertEqual(run_cfg(ORCH_CLOUD_PROVIDER="deepseek",
                                 DEEPSEEK_API_KEY="")["key"], "")
        self.assertEqual(run_cfg(ORCH_CLOUD_PROVIDER="deepseek",
                                 DEEPSEEK_API_KEY="sk-ok")["key"], "sk-ok")

    def test_direct_key_and_key_env_overrides(self):
        cfg = run_cfg(ORCH_CLOUD_PROVIDER="nvidia", ORCH_CLOUD_API_KEY="nvapi-direct",
                      NVIDIA_API_KEY="nvapi-env")
        self.assertEqual(cfg["key"], "nvapi-direct")
        self.assertEqual(cfg["key_env"], "ORCH_CLOUD_API_KEY")
        cfg = run_cfg(ORCH_CLOUD_PROVIDER="nvidia", ORCH_CLOUD_API_KEY_ENV="MY_KEY",
                      MY_KEY="nvapi-x", NVIDIA_API_KEY="nvapi-env")
        self.assertEqual(cfg["key"], "nvapi-x")
        self.assertEqual(cfg["key_env"], "MY_KEY")
        # A direct key is the value; a direct key on DeepSeek still needs sk-.
        cfg = run_cfg(ORCH_CLOUD_PROVIDER="deepseek", ORCH_CLOUD_API_KEY="sk-direct")
        self.assertEqual(cfg["key"], "sk-direct")
        self.assertEqual(cfg["key_env"], "ORCH_CLOUD_API_KEY")
        self.assertEqual(run_cfg(ORCH_CLOUD_PROVIDER="deepseek",
                                 ORCH_CLOUD_API_KEY="nvapi-direct")["key"], "")

    def test_base_url_model_and_max_tokens_overrides(self):
        cfg = run_cfg(ORCH_CLOUD_PROVIDER="nvidia", ORCH_CLOUD_BASE_URL="https://nim.test/v1/",
                      NVIDIA_API_KEY="nvapi-test", ORCH_CLOUD_MODEL="cloud-model",
                      ORCH_DEEPSEEK_MODEL="plan-model", ORCH_CLOUD_MAX_TOKENS="4096")
        self.assertEqual(cfg["base_url"], "https://nim.test/v1")
        self.assertEqual(cfg["planner_model"], "plan-model")
        self.assertEqual(cfg["cloud_model"], "cloud-model")
        self.assertEqual(cfg["max_tokens"], 4096)

    def test_saved_deepseek_model_names_are_ignored_for_nvidia(self):
        cfg = run_cfg(ORCH_CLOUD_PROVIDER="nvidia", NVIDIA_API_KEY="nvapi-test",
                      ORCH_DEEPSEEK_MODEL="deepseek-v4-pro", ORCH_CLOUD_MODEL="deepseek-flash")
        self.assertEqual(cfg["planner_model"], "qwen/qwen4-35b-a3b")
        self.assertEqual(cfg["cloud_model"], "qwen/qwen4-35b-a3b")
        # Explicit non-DeepSeek model names still win.
        cfg = run_cfg(ORCH_CLOUD_PROVIDER="nvidia", NVIDIA_API_KEY="nvapi-test",
                      ORCH_DEEPSEEK_MODEL="qwen/qwen4-35b-a3b", ORCH_CLOUD_MODEL="moonshotai/kimi-k3.1-pro")
        self.assertEqual(cfg["planner_model"], "qwen/qwen4-35b-a3b")
        self.assertEqual(cfg["cloud_model"], "moonshotai/kimi-k3.1-pro")

    def test_max_tokens_deepseek_honours_deepseek_limit(self):
        cfg = run_cfg(ORCH_CLOUD_PROVIDER="deepseek", DEEPSEEK_API_KEY="sk-test",
                      ORCH_DEEPSEEK_MAX_TOKENS="65536")
        self.assertEqual(cfg["max_tokens"], 65536)
        cfg = run_cfg(ORCH_CLOUD_PROVIDER="deepseek", DEEPSEEK_API_KEY="sk-test",
                      ORCH_DEEPSEEK_MAX_TOKENS="65536", ORCH_CLOUD_MAX_TOKENS="2048")
        self.assertEqual(cfg["max_tokens"], 2048)
        # ORCH_DEEPSEEK_MAX_TOKENS is a DeepSeek setting; NVIDIA keeps its own 65536 default.
        cfg = run_cfg(ORCH_CLOUD_PROVIDER="nvidia", NVIDIA_API_KEY="nvapi-test",
                      ORCH_DEEPSEEK_MAX_TOKENS="32768")
        self.assertEqual(cfg["max_tokens"], 65536)

    def test_unknown_provider_needs_explicit_base_and_key_env(self):
        cfg = run_cfg(ORCH_CLOUD_PROVIDER="openrouter")
        self.assertEqual(cfg["provider"], "openrouter")
        self.assertEqual(cfg["base_url"], "")
        self.assertEqual(cfg["key"], "")
        self.assertEqual(cfg["key_env"], "")
        self.assertFalse(cfg["is_deepseek"])
        self.assertEqual(cfg["max_tokens"], 65536)
        cfg = run_cfg(ORCH_CLOUD_PROVIDER="openrouter",
                      ORCH_CLOUD_BASE_URL="https://openrouter.ai/api/v1/",
                      ORCH_CLOUD_API_KEY_ENV="OPENROUTER_API_KEY",
                      OPENROUTER_API_KEY="or-key", ORCH_CLOUD_MODEL="x/y")
        self.assertEqual(cfg["base_url"], "https://openrouter.ai/api/v1")
        self.assertEqual(cfg["key"], "or-key")
        self.assertEqual(cfg["key_env"], "OPENROUTER_API_KEY")
        self.assertEqual(cfg["planner_model"], "x/y")
        self.assertEqual(cfg["cloud_model"], "x/y")

    @unittest.skipUnless(os.name == "nt", "HKCU\\Environment is Windows-only")
    def test_missing_values_are_copied_from_hkcu_environment(self):
        values = {"ORCH_CLOUD_PROVIDER": "nvidia",
                  "NVIDIA_API_KEY": "nvapi-from-registry",
                  "ORCH_CLOUD_MODEL": "registry-model"}

        class Key:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def query(_key, name):
            if name in values:
                return values[name], 1
            raise OSError("missing")

        fake = types.ModuleType("winreg")
        fake.HKEY_CURRENT_USER = object()
        fake.Environment = "Environment"
        fake.OpenKey = lambda root, path: Key()
        fake.QueryValueEx = query
        with mock.patch.dict(os.environ, dict(CLEAN)), \
                mock.patch.dict(sys.modules, {"winreg": fake}):
            cfg = common.cloud_config()
            self.assertEqual(os.environ.get("NVIDIA_API_KEY"), "nvapi-from-registry")
            self.assertEqual(os.environ.get("ORCH_CLOUD_PROVIDER"), "nvidia")
            self.assertEqual(os.environ.get("ORCH_CLOUD_MODEL"), "registry-model")
        self.assertEqual(cfg["provider"], "nvidia")
        self.assertEqual(cfg["key"], "nvapi-from-registry")
        self.assertEqual(cfg["cloud_model"], "registry-model")


class CloudPatchTest(unittest.TestCase):
    def test_old_defaults(self):
        text = common_patch("http://127.0.0.1:9", "deepseek-flash")
        self.assertIn("apiKeyEnv: DEEPSEEK_API_KEY", text)
        self.assertIn("displayName: DeepSeek API", text)
        self.assertIn("baseURL: http://127.0.0.1:9", text)
        self.assertIn("- id: deepseek-flash", text)
        self.assertEqual(text.count("maxTokens: 65536"), 2)   # model block + policy
        self.assertIn("maxTokens: 16384", text)               # the user's ollama policy untouched
        self.assertIn("cloud-worker (DeepSeek API)", text)

    def test_new_provider_args(self):
        text = common_patch("http://127.0.0.1:9/v1", "qwen/qwen4-35b-a3b",
                            key_env="NVIDIA_API_KEY", display_name="NVIDIA",
                            max_tokens=8192)
        self.assertNotIn("DEEPSEEK_API_KEY", text)
        self.assertIn("apiKeyEnv: NVIDIA_API_KEY", text)
        self.assertIn("displayName: NVIDIA", text)
        self.assertIn("- id: qwen/qwen4-35b-a3b", text)
        self.assertIn("model: qwen/qwen4-35b-a3b", text)
        self.assertEqual(text.count("maxTokens: 8192"), 2)   # model block + policy
        self.assertEqual(text.count("apiKeyEnv: NVIDIA_API_KEY"), 1)


def common_patch(base, model, **kw):
    import liveproxy
    return liveproxy.make_cloud_patch(SAMPLE_PATCH, base, model, **kw)


class CloudPriceTest(unittest.TestCase):
    def at_hour(self, hour):
        base = real_dt.datetime(2026, 12, 16, hour, 0, 0, tzinfo=real_dt.timezone.utc)  # Wednesday

        class Fixed(real_dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return base if tz else base.replace(tzinfo=None)

        return mock.patch.object(o.datetime, "datetime", Fixed)

    def test_non_deepseek_costs_zero_without_explicit_prices(self):
        env = dict(CLEAN, ORCH_CLOUD_PROVIDER="nvidia")
        with mock.patch.dict(os.environ, env):
            self.assertEqual(o.cloud_price("qwen/qwen4-35b-a3b", 1_000_000, 0, 1_000_000), 0.0)
            # The built-in flash/pro defaults must not apply to another provider.
            self.assertEqual(o.cloud_price("deepseek-flash", 1_000_000, 0, 1_000_000), 0.0)

    def test_non_deepseek_uses_explicit_prices_only(self):
        env = dict(CLEAN, ORCH_CLOUD_PROVIDER="nvidia",
                   ORCH_CLOUD_PRICES='{"qwen": [1, 2, 3]}')
        with mock.patch.dict(os.environ, env), self.at_hour(2):
            self.assertAlmostEqual(o.cloud_price("qwen/qwen4-35b-a3b", 1_000_000, 0, 1_000_000), 5.0)
            self.assertEqual(o.cloud_price("deepseek-flash", 1_000_000, 0, 1_000_000), 0.0)
        with mock.patch.dict(os.environ, env), self.at_hour(12):
            self.assertAlmostEqual(o.cloud_price("qwen/qwen4-35b-a3b", 1_000_000, 0, 1_000_000), 2.5)

    def test_deepseek_prices_unchanged(self):
        with mock.patch.dict(os.environ, dict(CLEAN)), self.at_hour(2):
            self.assertAlmostEqual(o.cloud_price("deepseek-flash", 1_000_000, 0, 1_000_000), 1.5)


class MockAPI:
    """A tiny OpenAI-compatible server (GET /v1/models, POST /v1/chat/completions)."""

    def __init__(self):
        self.requests = []
        self.models = ["deepseek-chat", "deepseek-flash", "qwen/qwen4-35b-a3b"]
        self.reply = '```json\n{"ok": true, "numbers": [1, 2]}\n```'
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, payload):
                body = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                outer.requests.append({"method": "GET", "path": self.path,
                                       "headers": dict(self.headers), "body": None})
                if self.path.endswith("/models"):
                    self._json({"data": [{"id": m} for m in outer.models]})
                else:
                    self.send_error(404)

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                try:
                    body = json.loads(raw or b"{}")
                except ValueError:
                    body = {}
                outer.requests.append({"method": "POST", "path": self.path,
                                       "headers": dict(self.headers), "body": body})
                if not self.path.endswith("/chat/completions"):
                    self.send_error(404)
                    return
                if body.get("stream"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    events = [
                        {"choices": [{"delta": {"reasoning_content": "tænk 1"}}]},
                        {"choices": [{"delta": {"reasoning": "tænk 2"}}]},
                        {"choices": [{"delta": {"content": '{"ok": '}}]},
                        {"choices": [{"delta": {"content": "true}"}}]},
                        {"choices": [{"delta": {}, "finish_reason": "stop"}]},
                        {"choices": [], "usage": {"prompt_tokens": 11, "completion_tokens": 7}},
                    ]
                    for ev in events:
                        self.wfile.write(("data: " + json.dumps(ev) + "\n\n").encode())
                        self.wfile.flush()
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                else:
                    self._json({"choices": [{"message": {"role": "assistant",
                                                         "reasoning_content": "tænk",
                                                         "content": outer.reply},
                                             "finish_reason": "stop"}],
                                "usage": {"prompt_tokens": 10, "completion_tokens": 4}})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def posts(self):
        return [r for r in self.requests if r["method"] == "POST"]

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


class PlannerMockTest(unittest.TestCase):
    def setUp(self):
        self.api = MockAPI()
        self.addCleanup(self.api.stop)
        self.tmp = tempfile.TemporaryDirectory(prefix="orch_cloud_live_")
        self.addCleanup(self.tmp.cleanup)

    def test_nvidia_planner_call_against_mock(self):
        env = dict(CLEAN, ORCH_CLOUD_PROVIDER="nvidia", NVIDIA_API_KEY="nvapi-test",
                   ORCH_CLOUD_BASE_URL=self.api.base,
                   ORCH_CLOUD_MODEL="qwen/qwen4-35b-a3b", ORCH_CLOUD_MAX_TOKENS="4096")
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(common, "load_user_env"), \
                mock.patch.object(o, "say"):
            p = o.DeepSeekPlanner()
            data = p.call("system", "user", {"type": "object", "required": ["ok"]})
        self.assertEqual(data, {"ok": True, "numbers": [1, 2]})
        post = self.api.posts()[-1]
        self.assertEqual(post["path"], "/v1/chat/completions")
        self.assertEqual(post["headers"].get("Authorization"), "Bearer nvapi-test")
        self.assertEqual(post["body"]["model"], "qwen/qwen4-35b-a3b")
        self.assertEqual(post["body"]["max_tokens"], 4096)
        self.assertNotIn("response_format", post["body"])

    def test_deepseek_planner_defaults_unchanged(self):
        env = dict(CLEAN, DEEPSEEK_API_KEY="sk-test", ORCH_CLOUD_BASE_URL=self.api.base)
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(common, "load_user_env"), \
                mock.patch.object(o, "say"):
            p = o.DeepSeekPlanner()
            self.assertEqual(p.model, "deepseek-flash")   # auto-picked from /models
            data = p.call("system", "user", {"type": "object", "required": ["ok"]})
        self.assertEqual(data["ok"], True)
        post = self.api.posts()[-1]
        self.assertEqual(post["headers"].get("Authorization"), "Bearer sk-test")
        self.assertEqual(post["body"]["model"], "deepseek-flash")
        self.assertEqual(post["body"]["max_tokens"], 131072)
        self.assertEqual(post["body"]["response_format"], {"type": "json_object"})

    def test_reviewer_uses_cloud_config(self):
        env = dict(CLEAN, ORCH_CLOUD_PROVIDER="nvidia", NVIDIA_API_KEY="nvapi-test",
                   ORCH_CLOUD_BASE_URL=self.api.base,
                   ORCH_CLOUD_MODEL="qwen/qwen4-35b-a3b", ORCH_CLOUD_MAX_TOKENS="2048")
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(common, "load_user_env"), \
                mock.patch.object(o, "say"):
            r = o.CloudReviewer(None)
            self.assertEqual(r.model, "qwen/qwen4-35b-a3b")
            data = r.call("system", "user", {"type": "object", "required": ["ok"]})
        self.assertEqual(data["ok"], True)
        post = self.api.posts()[-1]
        self.assertEqual(post["headers"].get("Authorization"), "Bearer nvapi-test")
        self.assertEqual(post["body"]["max_tokens"], 2048)
        self.assertNotIn("response_format", post["body"])

    def test_streaming_parses_reasoning_content_and_reasoning(self):
        env = dict(CLEAN, ORCH_CLOUD_PROVIDER="nvidia", NVIDIA_API_KEY="nvapi-test",
                   ORCH_CLOUD_BASE_URL=self.api.base,
                   ORCH_CLOUD_MODEL="qwen/qwen4-35b-a3b")
        live = Path(self.tmp.name)
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(common, "load_user_env"), \
                mock.patch.object(o, "say"), \
                mock.patch.object(o, "PLANNER_LIVE_DIR", live):
            data = o.DeepSeekPlanner().call("system", "user",
                                            {"type": "object", "required": ["ok"]})
        self.assertEqual(data, {"ok": True})
        post = self.api.posts()[-1]
        self.assertTrue(post["body"].get("stream"))
        self.assertNotIn("stream_options", post["body"])   # DeepSeek-only option
        files = list(live.glob("planner-*.live.txt"))
        self.assertEqual(len(files), 1)
        text = files[0].read_text(encoding="utf-8")
        self.assertIn("--- tænker ---", text)
        self.assertIn("tænk 1", text)
        self.assertIn("tænk 2", text)
        self.assertIn("--- skriver ---", text)
        self.assertIn('{"ok": true}', text)

    def test_json_object_tolerates_fences_and_prose(self):
        self.assertEqual(o.json_object('Here: ```json\n{"a": {"b": "}"}}\n``` done'),
                         {"a": {"b": "}"}})
        with self.assertRaises(ValueError):
            o.json_object("no object here")


class StartCloudTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="orch_startcloud_")
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.home = root / "dshhome"
        prof = self.home / "profiles" / "headless"
        prof.mkdir(parents=True)
        (prof / "cordis.patch.yml").write_text(SAMPLE_PATCH, encoding="utf-8")
        self.st = type("S", (), {"logs": root / "proj" / ".orch" / "logs"})()
        self.saved = {k: getattr(o, k) for k in
                      ("CLOUD", "CLOUD_MODEL", "CLOUD_PATCH", "LIVE_CLOUD", "REVIEWER", "CLOUD_LABEL")}
        self.addCleanup(self._restore)

    def _restore(self):
        live = o.LIVE_CLOUD
        if live is not None and live is not self.saved["LIVE_CLOUD"]:
            live.server.shutdown()
            live.server.server_close()
        for k, v in self.saved.items():
            setattr(o, k, v)

    def test_nvidia_starts_without_deepseek_key(self):
        env = dict(CLEAN, ORCH_CLOUD_PROVIDER="nvidia", NVIDIA_API_KEY="nvapi-test",
                   DSH_HOME=str(self.home))
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(common, "load_user_env"), \
                mock.patch.object(o, "say"), \
                mock.patch.object(o, "WORKER", "dsh"), \
                mock.patch.object(o, "CLOUD_MODEL", ""):
            o.start_cloud(self.st, True)
            self.assertFalse(os.environ.get("DEEPSEEK_API_KEY"))
            self.assertTrue(o.CLOUD)
            self.assertEqual(o.CLOUD_MODEL, "qwen/qwen4-35b-a3b")
            self.assertEqual(o.CLOUD_LABEL, "NVIDIA")
            self.assertIsNotNone(o.LIVE_CLOUD)
            text = o.CLOUD_PATCH.read_text(encoding="utf-8")
            self.assertIn("apiKeyEnv: NVIDIA_API_KEY", text)
            self.assertIn("displayName: NVIDIA", text)
            self.assertIn("- id: qwen/qwen4-35b-a3b", text)
            self.assertIn("model: qwen/qwen4-35b-a3b", text)
            self.assertNotIn("DEEPSEEK_API_KEY", text)
            self.assertNotIn("nvapi-test", text)   # the key is never written into the patch
            self.assertIn("baseURL: http://127.0.0.1:", text)   # through LiveProxy
            self.assertIn(f"baseURL: {o.LIVE_CLOUD.url}/v1", text)   # NIM's /v1 prefix is kept
            self.assertNotIn("reasoningEffort", text)   # dsh rejects it for this model
            # The API key reaches the dsh child through the environment.
            self.assertEqual(os.environ.get("NVIDIA_API_KEY"), "nvapi-test")
            self.assertEqual(o.REVIEWER.model, "qwen/qwen4-35b-a3b")

    def test_deepseek_patch_keeps_reasoning_effort(self):
        env = dict(CLEAN, ORCH_CLOUD_PROVIDER="deepseek", DEEPSEEK_API_KEY="sk-test",
                   DSH_HOME=str(self.home), ORCH_NO_LIVE="1")
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(common, "load_user_env"), \
                mock.patch.object(o, "say"), \
                mock.patch.object(o, "WORKER", "dsh"), \
                mock.patch.object(o, "CLOUD_MODEL", "deepseek-flash"), \
                mock.patch.object(o, "CLOUD_EFFORT", "high"), \
                mock.patch.object(o, "CLOUD", False), \
                mock.patch.object(o, "LIVE_CLOUD", None):
            o.start_cloud(self.st, True)
            self.assertTrue(o.CLOUD)
            text = o.CLOUD_PATCH.read_text(encoding="utf-8")
            self.assertIn("reasoningEffort: high", text)
            self.assertIn("apiKeyEnv: DEEPSEEK_API_KEY", text)

    def test_nvidia_missing_key_message(self):
        env = dict(CLEAN, ORCH_CLOUD_PROVIDER="nvidia", DSH_HOME=str(self.home))
        said = []
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(common, "load_user_env"), \
                mock.patch.object(o, "say", lambda m: said.append(m)), \
                mock.patch.object(o, "WORKER", "dsh"), \
                mock.patch.object(o, "CLOUD", False), \
                mock.patch.object(o, "CLOUD_MODEL", ""):
            o.start_cloud(self.st, True)
        self.assertFalse(o.CLOUD)
        self.assertTrue(any("NVIDIA_API_KEY mangler" in s for s in said), said)


if __name__ == "__main__":
    unittest.main()
