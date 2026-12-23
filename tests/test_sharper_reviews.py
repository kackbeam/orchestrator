"""Reviews that must say when a problem happens, and that see the changed files in full."""
import sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import orchestrator as o
import webview
from tests.test_test_review import Project


class Scenario(unittest.TestCase):
    F = {"severity": "important", "file": "a.py", "problem": "p", "fix": "f"}

    def sev(self, schema, **more):
        return o.norm_findings({"findings": [{**self.F, **more}]}, schema)["findings"][0]["severity"]

    def test_important_needs_a_scenario(self):
        for schema in (o.TEST_FINDINGS_SCHEMA, o.SCENARIO_FINDINGS_SCHEMA):
            self.assertIn("scenario", schema["properties"]["findings"]["items"]["required"])
            self.assertEqual(self.sev(schema), "minor")
            self.assertEqual(self.sev(schema, scenario=" "), "minor")
            self.assertEqual(self.sev(schema, scenario="tom liste giver 500"), "important")

    def test_the_other_reviews_are_unchanged(self):
        self.assertNotIn("scenario", o.FINDINGS_SCHEMA["properties"]["findings"]["items"]["properties"])
        self.assertEqual(self.sev(o.FINDINGS_SCHEMA), "important")
        self.assertEqual(self.sev(None), "important")

    def test_shown_on_the_page(self):
        self.assertEqual(webview.with_scenario({"problem": "p", "scenario": "s"}), "p Sker når: s")
        self.assertEqual(webview.with_scenario({"issue": "gammel"}), "gammel")


class WholeFiles(Project):
    def test_changed_files_in_full(self):
        lines = [f"linje {i}" for i in range(60)]
        (self.root / "app.py").write_text("\n".join(lines), encoding="utf-8")
        (self.root / "stor.py").write_text("y\n" * o.WHOLE_FILE_MAX, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "a")
        base = self.git("rev-parse", "HEAD")
        lines[50] = "ændret"
        (self.root / "app.py").write_text("\n".join(lines), encoding="utf-8")
        (self.root / "stor.py").write_text("z\n" + "y\n" * o.WHOLE_FILE_MAX, encoding="utf-8")
        (self.root / "ny.py").write_text("ny", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "b")
        t = o.whole_files(self.st, base, ["app.py", "stor.py", "ny.py"])
        self.assertIn("## app.py", t)
        self.assertIn("linje 0\n", t)                       # far from the change, so not in the diff
        self.assertIn("fylder for meget: stor.py", t)
        self.assertNotIn("ny.py", t)                        # a new file is whole in the diff already
        self.assertEqual(o.whole_files(self.st, base, ["andet.py"]), "")


if __name__ == "__main__":
    unittest.main()
