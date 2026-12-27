"""Hermes as worker: which model, provider and context it gets. Hermes itself is never started."""
import os, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import orchestrator as o
import webview

CONFIG = """_config_version: 60
model:
  base_url: https://integrate.api.nvidia.com/v1
  default: nvidia/nemotron
  provider: nvidia
providers:
  other:
    api: https://example.com/v1
  ollama-launch:
    api: http://127.0.0.1:11434/v1
    models:
      - qwen4-35b-64k:latest
    name: Ollama
runtime:
  url: http://127.0.0.1:11434
"""


class Hermes(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.home = Path(d.name)
        (self.home / "config.yaml").write_text(CONFIG, encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if not k.startswith("ORCH_")}
        env.update(HERMES_HOME=d.name, DSH_HOME=d.name)   # no dsh profile: the context comes from the name
        for p in (mock.patch.dict(os.environ, env, clear=True), mock.patch.object(o, "WORKER", "hermes"),
                  mock.patch.object(o, "SETTINGS", {"dsh_model": "qwen4-35b-128k:latest"})):
            p.start()
            self.addCleanup(p.stop)

    def command(self):
        """The command run_worker starts, and what it says."""
        task = {"id": "M1.T1", "title": "t", "prompt": "p", "files": [], "done_when": "d", "test": "x", "attempts": 1}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(o, "_drive_worker") as run, \
                mock.patch.object(o.strata_server, "release"), mock.patch.object(o, "say") as say:
            st = o.State(d)
            st.data = {"goal": "g", "milestones": []}
            run.side_effect = lambda cmd, prompt, live, final, log, st: [
                log(x).write_text("ok", encoding="utf-8") for x in (".out.txt", ".err.txt")]
            o.run_worker(st, task)
        return run.call_args[0][0], " ".join(str(c[0][0]) for c in say.call_args_list)

    def after(self, cmd, flag):
        return cmd[cmd.index(flag) + 1] if flag in cmd else None

    def test_the_default_is_the_local_model_on_ollama(self):
        cmd, said = self.command()
        self.assertEqual((self.after(cmd, "-m"), self.after(cmd, "--provider")), ("qwen4-35b-64k:latest", "ollama-launch"))
        self.assertNotIn("ORCH_HERMES_PROVIDER", said)

    def test_a_chosen_model_and_provider(self):
        os.environ.update(ORCH_HERMES_MODEL="glimmer-128k", ORCH_HERMES_PROVIDER="mine")
        cmd, _ = self.command()
        self.assertEqual((self.after(cmd, "-m"), self.after(cmd, "--provider")), ("glimmer-128k", "mine"))

    def test_without_ollama_in_the_config_it_warns(self):
        for text in (CONFIG.replace("11434/v1", "9999/v1"), None):   # another port, and no file at all
            f = self.home / "config.yaml"
            f.write_text(text, encoding="utf-8") if text else f.unlink()
            cmd, said = self.command()
            self.assertNotIn("--provider", cmd)
            self.assertIn("ORCH_HERMES_PROVIDER", said)

    def test_the_context_is_hermes_own(self):
        self.assertEqual(o.worker_ctx_k(), 64)
        os.environ["ORCH_HERMES_MODEL"] = "qwen4-35b-256k:latest"
        self.assertEqual(o.worker_ctx_k(), 256)
        os.environ["ORCH_WORKER_CONTEXT_K"] = "32"
        self.assertEqual(o.worker_ctx_k(), 32)

    def test_the_context_of_the_other_workers(self):
        for worker, settings, k in (("dsh", {"dsh_model": "qwen4-35b-128k:latest"}, 128), ("dsh", {}, 64),
                                    ("claude", {"dsh_model": "qwen4-35b-128k:latest"}, 200)):
            with mock.patch.object(o, "WORKER", worker), mock.patch.object(o, "SETTINGS", settings), \
                    mock.patch.object(o, "CLOUD_ONLY", False):
                self.assertEqual(o.worker_ctx_k(), k)

    def test_a_cloud_only_run_without_a_chosen_model_has_the_clouds_context(self):
        with mock.patch.object(o, "WORKER", "dsh"), mock.patch.object(o, "SETTINGS", {}), mock.patch.object(o, "CLOUD_ONLY", True):
            self.assertEqual(o.worker_ctx_k(), o.CLOUD_CONTEXT // 1024)

    def test_the_page_names_the_same_default(self):
        src = Path(webview.__file__).read_text(encoding="utf-8")
        name = o.HERMES_MODEL.removesuffix(":latest")
        self.assertIn(f'hermes_model: "{name}"', src)
        self.assertIn(f'(v.hermes_model || "{name}")', src)


if __name__ == "__main__":
    unittest.main()
