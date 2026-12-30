"""Reviews that must say when a problem happens, and that see the changed files in full."""
import sys, unittest
from pathlib import Path
from unittest import mock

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


class Order(Project):
    def write(self, name, text="x\n"):
        (self.root / name).parent.mkdir(parents=True, exist_ok=True)
        (self.root / name).write_text(text, encoding="utf-8")

    def test_the_program_comes_before_tests_data_and_documents(self):
        names = ["analyse.md", "app/src/main/java/a/Main.kt", "app/src/test/java/a/MainTest.kt", "docs/manual/en/part1.md", "protocol/vectors.json",
                 "receiver/js/shell.js", "release/Manual.pdf", "tools/build.py", "tools/test_all.py"]
        self.assertEqual(sorted(names, key=o.review_rank),
                         ["app/src/main/java/a/Main.kt", "receiver/js/shell.js", "tools/build.py", "app/src/test/java/a/MainTest.kt", "tools/test_all.py",
                          "protocol/vectors.json", "analyse.md", "docs/manual/en/part1.md", "release/Manual.pdf"])

    def test_documents_do_not_push_out_the_code(self):
        self.write("start.txt")
        self.git("add", "start.txt")
        self.git("commit", "-q", "-m", "start 2")
        base = self.git("rev-parse", "HEAD")
        for i in range(9):                                   # 9 x 25,000 characters: more than there is room for
            self.write(f"docs/{i}.md", "tekst\n" * 6000)
        self.write("receiver/shell.js", "let shell = 1;\n")
        self.git("add", "docs", "receiver")
        self.git("commit", "-q", "-m", "M1.T1: t")
        asked = []
        reviewer = mock.Mock(review=lambda st, what, system, user, schema: asked.append(user))
        m = {"title": "M1 – t", "rationale": "r", "base": base, "tasks": [{**self.task, "status": "done"}]}
        with mock.patch.object(o, "role_reviewer", return_value=reviewer), mock.patch.object(o, "REVIEW_MILESTONE", True):
            o.review_milestone(self.st, m)
        self.assertIn("+let shell = 1;", asked[0])
        self.assertIn("(diff for docs/8.md udeladt: for stor samlet diff)", asked[0])

    def test_whole_files_take_the_program_first(self):
        for f in ("README.md", "app.py"):
            self.write(f, "x\n" * 500)
        self.git("add", "README.md", "app.py")
        self.git("commit", "-q", "-m", "a")
        base = self.git("rev-parse", "HEAD")
        self.write("README.md", "y\n" * 500)
        self.write("app.py", "x\n" * 499 + "z\n")
        self.git("commit", "-q", "-am", "b")
        with mock.patch.object(o, "WHOLE_FILES_MAX", 1500):
            t = o.whole_files(self.st, base, ["README.md", "app.py"])
        self.assertIn("## app.py", t)
        self.assertIn("fylder for meget: README.md", t)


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
