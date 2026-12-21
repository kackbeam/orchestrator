"""The cloud model pool: which model the orchestrator picks for a cloud attempt."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import orch_common as common  # noqa: E402
import orchestrator as o  # noqa: E402

NV_A = {"provider": "nvidia", "model": "nv/a"}
NV_B = {"provider": "nvidia", "model": "nv/b"}
DS = {"provider": "deepseek", "model": "deepseek-flash"}


class PoolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.results = Path(self.tmp) / "results.jsonl"
        self.results.write_text("\n".join(json.dumps(r) for r in [
            {"type": "worker", "kind": "nvidia", "model": "nv/a", "score": 90},
            {"type": "worker", "kind": "nvidia", "model": "nv/b", "score": 60},
            {"type": "worker", "kind": "cloud", "model": "deepseek-flash", "score": 92},
        ]), encoding="utf-8")
        self.patches = [mock.patch.object(o, "BENCH_RESULTS", self.results),
                        mock.patch.object(o, "CLOUD_HEALTH", {})]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def pool(self, *entries):
        return mock.patch.dict(os.environ, {"ORCH_CLOUD_POOL": json.dumps(list(entries))})

    def test_empty_pool_picks_nothing(self):
        with mock.patch.dict(os.environ, {"ORCH_CLOUD_POOL": ""}):
            pick, skipped = o.pick_cloud()
        self.assertIsNone(pick)
        self.assertEqual(skipped, [])

    def test_best_score_band_wins(self):
        with self.pool(NV_B, NV_A):
            pick, _ = o.pick_cloud()
        self.assertEqual(pick[:2], ("nvidia", "nv/a"))

    def test_free_nvidia_before_paid_deepseek_at_equal_score(self):
        self.results.write_text(json.dumps({"type": "worker", "kind": "nvidia", "model": "nv/a", "score": 91}) + "\n"
                                + json.dumps({"type": "worker", "kind": "cloud", "model": "deepseek-flash", "score": 92}) + "\n",
                                encoding="utf-8")
        with self.pool(DS, NV_A):
            pick, _ = o.pick_cloud()
        self.assertEqual(pick[:2], ("nvidia", "nv/a"))

    def test_down_model_is_skipped_with_reason(self):
        o.CLOUD_HEALTH["nvidia|nv/a"] = {"down_until": time.time() + 600, "err": "HTTP 504"}
        with self.pool(NV_A, NV_B):
            pick, skipped = o.pick_cloud()
        self.assertEqual(pick[:2], ("nvidia", "nv/b"))
        self.assertTrue(any("nv/a" in s and "nede" in s for s in skipped))

    def test_down_expires(self):
        o.CLOUD_HEALTH["nvidia|nv/a"] = {"down_until": time.time() - 1, "err": "x"}
        with self.pool(NV_A):
            pick, _ = o.pick_cloud()
        self.assertEqual(pick[:2], ("nvidia", "nv/a"))

    def test_slow_model_is_used_last(self):
        o.CLOUD_HEALTH["nvidia|nv/a"] = {"tps": 2.0}
        with self.pool(NV_A, NV_B):
            pick, skipped = o.pick_cloud()
        self.assertEqual(pick[:2], ("nvidia", "nv/b"))
        self.assertEqual(skipped, [])   # nv/a is not picked, and nothing was skipped because it is slow

    def test_all_down_returns_none(self):
        o.CLOUD_HEALTH["nvidia|nv/a"] = {"down_until": time.time() + 600, "err": "x"}
        with self.pool(NV_A):
            pick, skipped = o.pick_cloud()
        self.assertIsNone(pick)
        self.assertEqual(len(skipped), 1)

    def test_speed_is_smoothed(self):
        with mock.patch.object(o, "save_cloud_health"):
            o.record_cloud_speed(None, "nvidia", "nv/a", 100, 10)   # 10 tok/s
            o.record_cloud_speed(None, "nvidia", "nv/a", 100, 5)    # 20 tok/s
        self.assertEqual(o.CLOUD_HEALTH["nvidia|nv/a"]["tps"], 13.0)   # 0.7*10 + 0.3*20

    def test_choose_skips_a_model_that_fails_its_probe(self):
        probes = {"nv/a": "HTTP 504: timeout", "nv/b": None}
        used = []
        with self.pool(NV_A, NV_B), \
                mock.patch.object(o, "probe_cloud", side_effect=lambda prov, m: probes[m]), \
                mock.patch.object(o, "use_cloud", side_effect=lambda st, prov, m: used.append(m) or True), \
                mock.patch.object(o, "save_cloud_health"), mock.patch.object(o, "CLOUD", True), \
                mock.patch.object(o, "CLOUD_PROVIDER", "deepseek"), mock.patch.object(o, "CLOUD_MODEL", "deepseek-flash"):
            self.assertTrue(o.choose_cloud(None))
        self.assertEqual(used, ["nv/b"])
        self.assertTrue(o.CLOUD_HEALTH["nvidia|nv/a"]["down_until"] > time.time())

    def test_invalid_pool_text_gives_empty_pool(self):
        with mock.patch.dict(os.environ, {"ORCH_CLOUD_POOL": "ikke json"}):
            self.assertEqual(o.cloud_pool(), [])


if __name__ == "__main__":
    unittest.main()
