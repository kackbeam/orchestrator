"""Checks the JavaScript embedded in webview.py (syntax only; node is optional)."""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import webview as wv  # noqa: E402


class PageTest(unittest.TestCase):
    def test_page_has_placeholders(self):
        for token in ("@@PROJECT@@", "@@ROOT@@", "@@VER@@", "@@PID@@"):
            self.assertIn(token, wv.PAGE)

    def test_test_status_lives_in_the_header_card(self):
        self.assertIn('id="htest"', wv.PAGE)      # the "test runs outside the sandbox" clue
        self.assertNotIn('id="xpt"', wv.PAGE)      # ... is no longer drawn inside the XP bar
        self.assertIn("function updateTest", wv.PAGE)
        self.assertIn("s.stopped", wv.PAGE)       # the stop reason is shown in the status card

    def test_settings_are_cloud_provider_aware(self):
        self.assertIn("cloud_defaults", wv.PAGE)
        self.assertIn("cloud_label", wv.PAGE)
        self.assertNotIn('deepseek_model: "deepseek-flash", cloud_model: "deepseek-flash"', wv.PAGE)

    def test_bench_lists_configured_cloud_provider_models(self):
        self.assertIn('o.cloud_label || "DeepSeek"', wv.PAGE)
        self.assertIn("☁ ${cl} (sky) · ${dflt}", wv.PAGE)
        self.assertNotIn('[["deepseek:", "☁ DeepSeek (sky)"]', wv.PAGE)

    def test_javascript_syntax(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node er ikke installeret")
        m = re.search(r"<script>\n(.*?)\n</script></body></html>", wv.PAGE, re.S)
        self.assertIsNotNone(m)
        js = (m.group(1).replace("@@ROOT@@", json.dumps("C:\\x"))
              .replace("@@VER@@", "abc").replace("@@PID@@", "0123456789"))
        with tempfile.TemporaryDirectory(prefix="orch_js_") as td:
            p = Path(td) / "page.js"
            p.write_text(js, encoding="utf-8")
            r = subprocess.run([node, "--check", str(p)], capture_output=True, text=True,
                               encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
