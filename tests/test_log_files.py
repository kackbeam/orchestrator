"""A file name tapped in the log opens the file. What may be shown, and which names become links. No server, no model."""
import json, re, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import docfiles, webview


class ReadSource(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.project, self.orch = base / "proj", base / "proj" / ".orch"
        for name, text in {"src/TokenParser.kt": "val æ = 1\n", "README.md": "# Hej", ".gitignore": "findings/\nprivate.txt\nout/\n",
                           "findings/e2e.txt": "gba=ok", "findings/run.json": "{}", "private.txt": "x", "out/a.kt": "x",
                           "web-token.txt": "x", "config/api_key.json": "x", "release.jks": "x", "local.properties": "x", ".env": "x",
                           ".orch/settings.json": "x", "findings/token.txt": "x"}.items():
            f = self.project / name
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text, encoding="utf-8")
        (base / "outside.txt").write_text("x", encoding="utf-8")
        subprocess.run(["git", "init", "-q", str(self.project)], check=True, capture_output=True)

    def read(self, path):
        return docfiles.read_source(self.orch, path)

    def test_code_and_the_tests_reports_can_be_read(self):
        got = self.read("src\\TokenParser.kt")
        self.assertEqual((got["path"], got["text"].strip(), got["cut"]), ("src/TokenParser.kt", "val æ = 1", False))
        self.assertEqual(self.read("findings/e2e.txt")["text"], "gba=ok")

    def test_keys_and_what_git_ignores_stay_closed(self):
        for path in ("private.txt", "out/a.kt", "findings/run.json", "findings/token.txt", "web-token.txt", "config/api_key.json",
                     "release.jks", "local.properties", "WEB-TOKEN.TXT", ".env", ".orch/settings.json", "src/../.env"):
            with self.subTest(path):
                self.assertEqual(list(self.read(path)), ["error"])

    def test_nothing_outside_the_project(self):
        for path in ("../outside.txt", "src/../../outside.txt", str(self.project.parent / "outside.txt"), "/etc/passwd", "", "src"):
            with self.subTest(path):
                self.assertEqual(list(self.read(path)), ["error"])

    def test_other_files(self):
        (self.project / "a.bin").write_bytes(b"\0\1\2")
        self.assertEqual(self.read("a.bin")["error"], "filen er ikke tekst")
        (self.project / "u16.txt").write_bytes("æøå".encode("utf-16"))
        self.assertEqual(self.read("u16.txt")["text"], "æøå")
        (self.project / "src" / "TokenParser.kt").unlink()
        self.assertIn("findes ikke", self.read("src/TokenParser.kt")["error"])


@unittest.skipUnless(shutil.which("node"), "node mangler")
class Links(unittest.TestCase):
    def test_which_names_open_a_file(self):
        src = Path(webview.__file__).read_text(encoding="utf-8")
        page = webview.PAGE if hasattr(webview, "PAGE") else src
        part = page[page.index("function fileOk("):page.index("function nlines(")]
        names = ["android\\src\\a.kt", "tools/test_e2e.py", "build.gradle.kts", "C:\\other\\a.py", "\\\\pc\\share\\a.py", "../a.py", ".orch/logs/a.txt",
                 "android\\src\\main\\res", "fun .*foo\\(", "a/very/long/na…", "**/*.kt", "min fil.txt"]
        js = ("const esc = s => s, escPath = s => s;\n" + part +
              f"\nconsole.log(JSON.stringify([{json.dumps(names)}.map(fileOk), fileLink('a\\\\b.py', 40), fileLink('res')]));")
        r = subprocess.run(["node", "-"], input=js, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        ok, link, plain = json.loads(r.stdout)
        self.assertEqual([n for n, k in zip(names, ok) if k], names[:3] + ["min fil.txt"])
        self.assertIn('data-file="a%2Fb.py" data-line="40"', link)
        self.assertNotIn("<a", plain)

    def test_paths_in_a_text_become_links(self):
        page = webview.PAGE
        part = page[page.index("function stripRoot("):page.index("function nlines(")]
        texts = ["E2E FAILED - se findings/android_e2e.txt", "fejl i tools/a.py:12.", 'File "C:\\proj\\src\\a.py", line 7, in main', "se src\\æ-b.kt og docs/x.md",
                 "<b>src/a.py</b> & mere", "C:\\other\\a.py", "https://x.dk/a/b.html", ".orch/logs/a.txt", "a.kt og/eller 3/4.5", "src/../../ude.txt", ""]
        js = ("const ROOT = 'C:\\\\proj', esc = s => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;'), escPath = esc; let ROOT_RE = null;\n" + part +
              f"\nconsole.log(JSON.stringify({json.dumps(texts)}.map(fileText)));")
        r = subprocess.run(["node", "-"], input=js, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        links = [re.findall(r'data-file="([^"]*)"(?: data-line="(\d+)")?>([^<]*)</a>', x) for x in out]
        self.assertEqual(links[:5], [[("findings%2Fandroid_e2e.txt", "", "findings/android_e2e.txt")], [("tools%2Fa.py", "12", "tools/a.py")],
                                     [("src%2Fa.py", "7", "src\\a.py")], [("src%2F%C3%A6-b.kt", "", "src\\æ-b.kt"), ("docs%2Fx.md", "", "docs/x.md")],
                                     [("src%2Fa.py", "", "src/a.py")]])
        self.assertEqual(links[5:], [[]] * 6)
        self.assertTrue(out[4].startswith("&lt;b>") and out[4].endswith("&lt;/b> &amp; mere"), out[4])   # the rest is still escaped
        self.assertTrue(out[1].endswith("</a>:12."), out[1])


if __name__ == "__main__":
    unittest.main()
