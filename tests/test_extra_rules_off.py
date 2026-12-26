"""A rule of the user's own with # or // in front stays in the settings, but the worker does not see it."""
import json, os, re, shutil, subprocess, sys, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import check, orchestrator

NODE = shutil.which("node")
PAGE = check.page_script((ROOT / "webview.py").read_text(encoding="utf-8"))


class ExtraRules(unittest.TestCase):
    def block(self, text):
        with mock.patch.dict(os.environ, {"ORCH_WORKER_EXTRA_RULES": text}):
            return orchestrator.worker_extra_rules_block()

    def test_a_switched_off_rule_does_not_reach_the_worker(self):
        got = self.block("Skriv korte svar\n# Brug sub_agent\n  // Kør alt to gange\r\nRet kun én fil")
        self.assertIn("\nSkriv korte svar\nRet kun én fil\n", got)
        self.assertNotIn("sub_agent", got)
        self.assertNotIn("to gange", got)

    def test_nothing_is_added_when_every_rule_is_off(self):
        self.assertEqual(self.block("# en\n\n//to"), "")

    def test_the_signs_inside_a_rule_do_nothing(self):
        for rule in ("Se https://example.com", "Brug farven #fff", "- C# først"):
            with self.subTest(rule=rule):
                self.assertIn(rule, self.block(rule))

    @unittest.skipUnless(NODE, "node is not installed")
    def test_the_page_counts_the_same_lines(self):
        line = re.search(r"^function rulesNote\(.*$", PAGE, re.M)[0]
        r = subprocess.run([NODE, "-"], capture_output=True, text=True, encoding="utf-8", timeout=30, input=line +
                           '\nconsole.log(JSON.stringify(["a", "# a", "a\\n  // b\\n#c\\nhttps://x"].map(rulesNote)))')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), ["1 / 4000 tegn", "3 / 4000 tegn · 1 regel slået fra", "21 / 4000 tegn · 2 regler slået fra"])


if __name__ == "__main__":
    unittest.main()
