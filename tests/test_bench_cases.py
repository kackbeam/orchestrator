"""Tests for the fixed model-test cases and how the web page lists them."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import bench_cases as bc  # noqa: E402
import webview as wv  # noqa: E402


class BenchCasesTest(unittest.TestCase):
    def test_worker_cases_are_w1_to_w5_and_scripts_compile(self):
        ids = [c["id"] for c in bc.WORKER_CASES]
        self.assertEqual(ids, ["W1", "W2", "W3", "W4", "W5"])
        for c in bc.WORKER_CASES:
            with self.subTest(case=c["id"]):
                compile(c["hidden"], f"{c['id']}-hidden.py", "exec")
                for name, text in c["seed"].items():
                    if name.endswith(".py"):
                        compile(text, name, "exec")
                self.assertTrue(c["task"]["test"].startswith("python tests\\"))
                self.assertTrue(c["task"]["files"])
                self.assertTrue(all(f.startswith("tools/") for f in c["task"]["files"]))

    def test_web_page_has_five_worker_cases_and_efficiency_chip(self):
        self.assertIn('worker: ["W1", "W2", "W3", "W4", "W5"]', wv.PAGE)
        self.assertIn("point/min", wv.PAGE)
        self.assertIn("BCASES[benchType].length", wv.PAGE)


if __name__ == "__main__":
    unittest.main()
