"""Antigravity as the worker ignores a leftover "Kun sky" setting, as Claude Code does.

Run: python -m unittest tests.test_antigravity_cloud_only
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class CloudOnlyOverride(unittest.TestCase):
    def test_the_worker_override_covers_antigravity(self):
        source = (ROOT / "orchestrator.py").read_text(encoding="utf-8")
        self.assertIn('if a.worker in ("claude", "antigravity"):', source)
        self.assertNotIn('if a.worker == "claude":   # every task', source)


if __name__ == "__main__":
    unittest.main()
