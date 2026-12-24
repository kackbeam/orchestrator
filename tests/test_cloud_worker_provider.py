"""Cloud worker can run on DeepSeek or NVIDIA NIM; the planner and reviews stay on DeepSeek.

No network and no real keys: the config is checked directly and the overlay is checked as text.
Run: python -m unittest tests.test_cloud_worker_provider
"""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import orch_common as common  # noqa: E402
import liveproxy  # noqa: E402
import webview  # noqa: E402

ENV_KEYS = ("ORCH_CLOUD_PROVIDER", "ORCH_CLOUD_BASE_URL", "ORCH_CLOUD_API_KEY", "ORCH_CLOUD_API_KEY_ENV",
            "ORCH_CLOUD_MODEL", "ORCH_DEEPSEEK_MODEL", "ORCH_CLOUD_MAX_TOKENS", "ORCH_DEEPSEEK_MAX_TOKENS",
            "NVIDIA_API_KEY", "DEEPSEEK_API_KEY")
PATCH = """- id: llm-pi-ai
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
"""


def env(**kv):
    base = {k: "" for k in ENV_KEYS}
    base.update(kv)
    return mock.patch.dict(os.environ, base, clear=False)


class CloudConfigTest(unittest.TestCase):
    def test_deepseek_is_the_default(self):
        with env(NVIDIA_API_KEY="nvapi-x", DEEPSEEK_API_KEY="sk-abc"):
            cfg = common.cloud_config("deepseek")
        self.assertEqual(cfg["base_url"], "https://api.deepseek.com")
        self.assertEqual(cfg["key_env"], "DEEPSEEK_API_KEY")
        self.assertTrue(cfg["is_deepseek"])
        self.assertEqual(cfg["cloud_model"], "")   # empty: the orchestrator picks a flash model from the API

    def test_nvidia_uses_its_own_key_and_default_model(self):
        with env(NVIDIA_API_KEY="nvapi-x", DEEPSEEK_API_KEY="sk-abc"):
            cfg = common.cloud_config("nvidia")
        self.assertEqual(cfg["base_url"], "https://integrate.api.nvidia.com/v1")
        self.assertEqual(cfg["key_env"], "NVIDIA_API_KEY")
        self.assertEqual(cfg["key"], "nvapi-x")
        self.assertFalse(cfg["is_deepseek"])
        self.assertEqual(cfg["cloud_model"], "nvidia/nemotron-3.5-super-vl-120b-a12b")

    def test_stale_deepseek_model_name_is_ignored_for_nvidia(self):
        with env(NVIDIA_API_KEY="nvapi-x", ORCH_CLOUD_MODEL="deepseek-flash", ORCH_DEEPSEEK_MODEL="deepseek-v4-pro"):
            cfg = common.cloud_config("nvidia")
        self.assertEqual(cfg["cloud_model"], "nvidia/nemotron-3.5-super-vl-120b-a12b")

    def test_the_run_drops_a_model_from_another_provider(self):
        import orchestrator
        for provider, model, left in (("nvidia", "gemini-helium", ""), ("gemini", "gemini-helium", "gemini-helium"),
                                      ("nvidia", "z-ai/glm-5.3-flash", "z-ai/glm-5.3-flash"), ("nvidia", "ny/model", "ny/model")):
            cfg = {"label": provider, "provider": provider, "key": "", "key_env": "K"}   # no key: stops right after the check
            with mock.patch.multiple(orchestrator, WORKER="dsh", CLOUD_MODEL=model, CLOUD_LABEL="", CLOUD_PROVIDER="",
                                     cloud_config=lambda: cfg, say=mock.Mock()):
                orchestrator.start_cloud(None, True)
                self.assertEqual(orchestrator.CLOUD_MODEL, left)

    def test_glm_can_be_chosen_for_nvidia(self):
        with env(NVIDIA_API_KEY="nvapi-x", ORCH_CLOUD_MODEL="z-ai/glm-5.3-flash"):
            cfg = common.cloud_config("nvidia")
        self.assertEqual(cfg["cloud_model"], "z-ai/glm-5.3-flash")

    def test_missing_key_gives_empty_key(self):
        with env(), mock.patch.object(common, "load_user_env", lambda *a: None):
            self.assertEqual(common.cloud_config("nvidia")["key"], "")

    def test_provider_defaults_to_environment_when_not_given(self):
        with env(ORCH_CLOUD_PROVIDER="nvidia", NVIDIA_API_KEY="nvapi-x"):
            self.assertEqual(common.cloud_config()["provider"], "nvidia")

    def test_the_worker_keeps_less_room_for_an_answer_than_the_planner(self):
        for provider, extra, want in (
                ("deepseek", {}, (131072, 65536)),
                ("nvidia", {}, (65536, 65536)),
                ("deepseek", {"ORCH_DEEPSEEK_MAX_TOKENS": "200000"}, (200000, 65536)),
                ("deepseek", {"ORCH_DEEPSEEK_MAX_TOKENS": "32768"}, (32768, 32768)),
                ("deepseek", {"ORCH_CLOUD_MAX_TOKENS": "100000"}, (100000, 100000))):   # chosen by the user: wins
            with self.subTest(provider=provider, extra=extra), env(**extra):
                cfg = common.cloud_config(provider)
                self.assertEqual((cfg["max_tokens"], cfg["worker_max_tokens"]), want)

    def test_the_run_gives_dsh_the_workers_number(self):
        import orchestrator
        made = mock.Mock(return_value="")   # no overlay: start_cloud stops right after it
        with env(DEEPSEEK_API_KEY="sk-abc", ORCH_NO_LIVE="1"):
            cfg = common.cloud_config("deepseek")
            with mock.patch.multiple(orchestrator, WORKER="dsh", CLOUD_MODEL="deepseek-flash", CLOUD_LABEL="", CLOUD_PROVIDER="",
                                     cloud_config=lambda: cfg, say=mock.Mock()), \
                    mock.patch.object(liveproxy, "make_cloud_patch", made):
                orchestrator.start_cloud(None, True)
        self.assertEqual(made.call_args.kwargs["max_tokens"], 65536)


class OverlayTest(unittest.TestCase):
    def test_nvidia_overlay_points_at_nim_and_its_key(self):
        text = liveproxy.make_cloud_patch(PATCH, "http://127.0.0.1:9999/v1", "minimaxai/minimax-m3.1-flash",
                                          60, 262144, "off", key_env="NVIDIA_API_KEY",
                                          display_name="NVIDIA", max_tokens=65536)
        self.assertIn("apiKeyEnv: NVIDIA_API_KEY", text)
        self.assertIn("displayName: NVIDIA", text)
        self.assertIn("baseURL: http://127.0.0.1:9999/v1", text)
        self.assertIn("- id: minimaxai/minimax-m3.1-flash", text)
        self.assertNotIn("DEEPSEEK_API_KEY", text)

    def test_deepseek_overlay_is_unchanged_by_default(self):
        text = liveproxy.make_cloud_patch(PATCH, "http://127.0.0.1:9999", "deepseek-flash", 60, 262144, "high")
        self.assertIn("apiKeyEnv: DEEPSEEK_API_KEY", text)
        self.assertIn("displayName: DeepSeek API", text)


class PriceTest(unittest.TestCase):
    def test_nvidia_cost_is_not_estimated_with_deepseek_prices(self):
        import orchestrator as o
        self.assertEqual(o.cloud_price("minimaxai/minimax-m3.1-flash", 1_000_000, 0, 1_000_000, "nvidia"), 0.0)

    def test_deepseek_cost_is_unchanged(self):
        import orchestrator as o
        self.assertGreater(o.cloud_price("deepseek-flash", 1_000_000, 0, 1_000_000, "deepseek"), 0.0)


class SettingsTest(unittest.TestCase):
    def test_provider_choice_is_accepted_and_bad_value_refused(self):
        ok, err = webview.clean_settings({"cloud_provider": "nvidia", "cloud_model": "z-ai/glm-5.3-flash"})
        self.assertIsNone(err)
        self.assertEqual(ok["cloud_provider"], "nvidia")
        self.assertEqual(ok["cloud_model"], "z-ai/glm-5.3-flash")
        _, err = webview.clean_settings({"cloud_provider": "azure"})
        self.assertIsNotNone(err)

    def test_page_offers_both_providers_with_their_models(self):
        models = webview.CLOUD_MODELS
        self.assertIn("nvidia/nemotron-3.5-super-vl-120b-a12b", models["nvidia"])
        self.assertNotIn("minimaxai/minimax-m3.1-flash", models["nvidia"])
        self.assertIn("qwen/qwen4-35b-a3b", models["nvidia"])
        self.assertIn("deepseek-flash", models["deepseek"])


if __name__ == "__main__":
    unittest.main()
