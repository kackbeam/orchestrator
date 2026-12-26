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

    def js(self, expr):
        code = PAGE.split("function ownRules(", 1)[1].split("function renderRules()", 1)[0]
        r = subprocess.run([NODE, "-"], capture_output=True, text=True, encoding="utf-8", timeout=30,
                           input=f"function ownRules({code}\nconsole.log(JSON.stringify({expr}));")
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def change(self, text, i, act, new=""):
        return self.js(f"ownChange({json.dumps(text)}, {i}, {json.dumps(act)}, {json.dumps(new)})")

    @unittest.skipUnless(NODE, "node is not installed")
    def test_the_page_switches_off_the_same_lines(self):
        text = "a\n  // b\n#c\nhttps://x\n\n//d\n- C# først"
        rules = [r for r in self.js(f"ownRules({json.dumps(text)})") if not r.get("blank")]
        self.assertEqual([(r["text"], r["off"]) for r in rules],
                         [("a", False), ("b", True), ("c", True), ("https://x", False), ("d", True), ("- C# først", False)])
        block = self.block(text).splitlines()
        for r in rules:
            with self.subTest(rule=r["text"]):
                self.assertEqual(r["text"] in block, not r["off"])

    @unittest.skipUnless(NODE, "node is not installed")
    def test_a_switch_changes_only_its_own_rule(self):
        text = "a\n\n#b\n   \nc"
        self.assertEqual(self.change(text, 0, "flip"), "// a\n\n#b\n   \nc")
        self.assertEqual(self.change(text, 1, "flip"), "a\n\nb\n   \nc")
        self.assertEqual(self.change(text, 2, "flip"), "a\n\n#b\n   \n// c")
        self.assertIsNone(self.change(text, 3, "flip"))

    @unittest.skipUnless(NODE, "node is not installed")
    def test_a_rule_of_several_lines_is_switched_off_whole(self):
        text = "Svar kort:\n  - uden tabeller\n  - på dansk\nRet kun én fil"
        off = self.change(text, 0, "flip")
        got = self.block(off)
        self.assertIn("Ret kun én fil", got)
        for part in ("Svar kort", "tabeller", "dansk"):
            self.assertNotIn(part, got)
        self.assertEqual(self.change(off, 0, "flip"), text)

    @unittest.skipUnless(NODE, "node is not installed")
    def test_add_edit_and_delete(self):
        self.assertEqual(self.change("", -1, "add", "en\nto"), "en\n  to")
        self.assertEqual(self.change("a\n// b", -1, "add", " c "), "a\n// b\nc")
        self.assertEqual(self.change("a\n// b", 1, "text", "ny"), "a\n// ny")
        self.assertEqual(self.change("a\n// b\nc", 1, "del"), "a\nc")


if __name__ == "__main__":
    unittest.main()
