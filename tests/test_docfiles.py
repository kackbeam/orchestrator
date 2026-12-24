"""The Dokumentation tab: which files are listed, and that nothing else can be read."""
import subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import docfiles


class DocFilesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.project, self.tool = base / "proj", base / "tool"
        for name, text in {"proj/README.md": "# Hej æøå", "proj/docs/a.md": "a", "proj/docs/pic.png": "png", "proj/main.py": "code",
                           "proj/node_modules/x/README.md": "x", "proj/.orch/note.md": "hidden", "proj/LICENSE": "MIT",
                           "proj/.wiki-cache/Home.md": "wiki", "tool/README.md": "tool", "tool/web-token.txt": "secret",
                           "tool/notify.txt": "secret", "outside.md": "outside"}.items():
            f = base / name
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text, encoding="utf-8")
        self.orch = self.project / ".orch"
        patch = mock.patch.object(docfiles, "HERE", self.tool)
        patch.start()
        self.addCleanup(patch.stop)

    def paths(self):
        return {r["id"]: [f["path"] for f in r["files"]] for r in docfiles.tree(self.orch)["roots"]}

    def test_tree(self):
        self.assertEqual(self.paths(), {"project": ["docs/a.md", "LICENSE", "README.md"], "project-wiki": ["Home.md"], "orch": ["README.md"]})

    def test_git_ignored_files_are_left_out(self):
        subprocess.run(["git", "init", "-q", str(self.project)], check=True)
        (self.project / ".gitignore").write_text("docs/\nnode_modules/\n.wiki-cache/\n")
        self.assertEqual(self.paths()["project"], ["LICENSE", "README.md"])
        self.assertIsNone(docfiles.read_doc(self.orch, "project", "docs/a.md"))

    def test_read(self):
        self.assertEqual(docfiles.read_doc(self.orch, "project", "README.md")["text"], "# Hej æøå")
        self.assertEqual(docfiles.read_doc(self.orch, "project-wiki", "Home.md")["text"], "wiki")
        self.assertEqual(docfiles.read_image(self.orch, "project", "docs/pic.png"), (b"png", "image/png"))

    def test_a_file_that_disappears_is_skipped(self):
        inside = docfiles._inside

        def deleted_right_after(root, path):
            real = inside(root, path)
            if real and path == "docs/a.md":
                real.unlink()
            return real
        with mock.patch.object(docfiles, "_inside", deleted_right_after):
            self.assertEqual(self.paths()["project"], ["LICENSE", "README.md"])

    def test_nothing_else_can_be_read(self):
        outside = str(self.project.parent / "outside.md")
        for root, path in (("orch", "web-token.txt"), ("orch", "notify.txt"), ("project", "main.py"), ("project", ".orch/note.md"),
                           ("project", "../outside.md"), ("project", "docs/../../outside.md"), ("project", "..\\outside.md"),
                           ("project", outside), ("project", "/README.md"), ("project", "README.md:x.md"), ("project", ""),
                           ("project", "\0.md"), ("nope", "README.md"), ("project", "node_modules/x/README.md")):
            self.assertIsNone(docfiles.read_doc(self.orch, root, path), path)
            self.assertIsNone(docfiles.read_image(self.orch, root, path), path)


if __name__ == "__main__":
    unittest.main()
