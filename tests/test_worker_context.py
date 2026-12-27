"""Which context window the planner is told the worker has."""
import os, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import orchestrator as o


class WorkerContext(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        env = {k: v for k, v in os.environ.items() if not k.startswith("ORCH_")}
        env["DSH_HOME"] = d.name   # no dsh profile: the context comes from the model's name
        p = mock.patch.dict(os.environ, env, clear=True)
        p.start()
        self.addCleanup(p.stop)

    def ctx(self, worker, settings, cloud_only=False):
        with mock.patch.object(o, "WORKER", worker), mock.patch.object(o, "SETTINGS", settings), \
                mock.patch.object(o, "CLOUD_ONLY", cloud_only):
            return o.worker_ctx_k()

    def test_a_chosen_model_has_its_own_and_dsh_alone_64k(self):
        chosen = {"dsh_model": "qwen4-35b-128k:latest"}
        self.assertEqual([self.ctx("dsh", chosen), self.ctx("dsh", {}), self.ctx("claude", chosen)], [128, 64, 200])

    def test_a_cloud_only_run_without_a_chosen_model_has_the_clouds_context(self):
        self.assertEqual(self.ctx("dsh", {}, cloud_only=True), o.CLOUD_CONTEXT // 1024)

    def test_the_variable_wins(self):
        os.environ["ORCH_WORKER_CONTEXT_K"] = "32"
        self.assertEqual(self.ctx("dsh", {"dsh_model": "qwen4-35b-128k:latest"}), 32)


if __name__ == "__main__":
    unittest.main()
