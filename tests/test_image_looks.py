"""The pictures behind the 👁 lines in the log: what is kept, what may be read, and how the line is drawn."""
import json, os, re, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import image_looks as il
import webview


class Looks(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name) / "proj"
        self.orch = self.root / ".orch"
        self.orch.mkdir(parents=True)

    def test_the_copy_survives_that_the_file_is_overwritten(self):
        look = il.save(self.orch, "docs\\a.png", [b"old"], ".png", " what? ", "a menu", "qwen")
        (self.root / "docs").mkdir()
        (self.root / "docs" / "a.png").write_bytes(b"new")
        d = il.info(self.orch, look, "docs\\a.png")
        self.assertEqual((d["path"], d["question"], d["answer"], d["model"], d["count"], d["kept"]), ("docs/a.png", "what?", "a menu", "qwen", 1, True))
        self.assertEqual(il.image(self.orch, look), (b"old", "image/png"))

    def test_all_frames_of_a_video_are_kept(self):
        look = il.save(self.orch, "clip.mp4", [b"1", b"2"], ".jpg", "", "x", "qwen")
        self.assertEqual(il.info(self.orch, look)["count"], 2)
        self.assertEqual(il.image(self.orch, look, 1), (b"2", "image/jpeg"))
        self.assertIsNone(il.image(self.orch, look, 2))

    def test_an_older_line_shows_the_file_as_it_is_now(self):
        (self.root / ".tmp").mkdir()
        (self.root / ".tmp" / "a.png").write_bytes(b"now")
        self.assertFalse(il.info(self.orch, "", ".tmp\\a.png")["kept"])
        self.assertEqual(il.image(self.orch, path=".tmp\\a.png")[0], b"now")
        self.assertIsNone(il.info(self.orch, "", ".tmp\\gone.png"))

    def test_only_pictures_inside_the_project(self):
        (self.root.parent / "out.png").write_bytes(b"x")
        (self.root / "secret.txt").write_text("x")
        for p in ("../out.png", str(self.root.parent / "out.png"), "secret.txt", "", "\0.png"):
            self.assertIsNone(il.image(self.orch, path=p), p)
            self.assertIsNone(il.info(self.orch, "", p), p)
        self.assertIsNone(il.image(self.orch, "../../x"))
        self.assertIsNone(il.info(self.orch, "*"))

    def test_the_oldest_are_deleted_and_nothing_else(self):
        looks = [il.save(self.orch, f"{i}.png", [b"x"], ".png", "", "", "m") for i in range(4)]
        d = il.folder(self.orch)
        for i, x in enumerate(looks):
            os.utime(d / f"{x}.json", (1000 + i, 1000 + i))
        (d / "note.json").write_text("{}")
        il.prune(d, keep=2)
        self.assertEqual({f.name for f in d.iterdir()}, {"note.json", *(f"{x}{e}" for x in looks[2:] for e in (".json", "-0.png"))})

    def test_a_full_disk_never_stops_the_worker(self):
        with mock.patch.object(Path, "write_bytes", side_effect=OSError):
            self.assertEqual(il.save(self.orch, "a.png", [b"x"], ".png", "", "", "m"), "")


class Line(unittest.TestCase):
    def look(self, text):
        page = Path(webview.__file__).read_text(encoding="utf-8")
        code = re.search(r"^function lookOf\(t\)\{.*?^\}\n", page, re.S | re.M)[0]
        js = f"const esc = s => s.replace(/</g, '&lt;'); {code} console.log(JSON.stringify(lookOf({json.dumps(text)})));"
        r = subprocess.run(["node", "-"], input=js, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_a_new_line_has_the_id_and_does_not_show_it(self):
        d = self.look("billede docs\\my shot.png beskrevet af qwen2.5vl:7b (3 s) #1a2b3c4d")
        self.assertEqual((d["id"], d["path"]), ("1a2b3c4d", "docs\\my shot.png"))
        self.assertNotIn("1a2b3c4d", d["html"])

    def test_an_older_line_still_opens_but_an_older_video_cannot(self):
        self.assertEqual(self.look("billede a.png beskrevet af qwen2.5vl:7b (GPU, 4 s)")["id"], "")
        self.assertIsNone(self.look("video a.mp4 beskrevet af qwen2.5vl:7b (4 s)"))
        self.assertIsNone(self.look("noget andet"))


if __name__ == "__main__":
    unittest.main()
