"""Reports under findings/ that git ignores are moved away when a task is given up (put_away_reports).

The stash takes a given-up task's work, but not the files git ignores. Reports the task wrote in an ignored findings/
stayed and described code that was rolled back, so a later task's test failed on them in attempt after attempt.

Run: python -m unittest tests.test_put_away_reports
"""
import os, subprocess, sys, tempfile, time, types, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import orchestrator as o


def sh(proj, *args):
    subprocess.run(["git", "-C", str(proj), *args], check=True, capture_output=True)


class PutAwayReports(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.proj = Path(tmp.name)
        sh(self.proj, "init", "-q")
        sh(self.proj, "config", "user.email", "t@example.com")
        sh(self.proj, "config", "user.name", "t")
        (self.proj / "findings" / "sub").mkdir(parents=True)
        (self.proj / "app.py").write_text("x = 1\n", encoding="utf-8")
        self.st = types.SimpleNamespace(proj=self.proj)
        self.started = time.time() - 60

    def ignore_findings(self):
        (self.proj / ".gitignore").write_text("findings/\n", encoding="utf-8")
        sh(self.proj, "add", ".gitignore", "app.py")
        sh(self.proj, "commit", "-q", "-m", "start")

    def write(self, rel, text="rapport\n", age=0):
        p = self.proj / rel
        p.write_text(text, encoding="utf-8")
        t = time.time() - age
        os.utime(p, (t, t))
        return p

    def test_reports_written_by_the_task_are_moved_and_older_ones_stay(self):
        self.ignore_findings()
        self.write("findings/old.txt", age=3600)                 # from before the task
        self.write("findings/release_apk.txt", "size=18264776\n")
        self.write("findings/sub/e2e.txt")
        folder, moved = o.put_away_reports(self.st, {"id": "M40.T4", "started_at": self.started})
        self.assertEqual(sorted(moved), ["findings/release_apk.txt", "findings/sub/e2e.txt"])
        self.assertTrue(folder.startswith(".orch/rolled-back/M40.T4-"))
        self.assertTrue((self.proj / "findings/old.txt").exists())
        self.assertFalse((self.proj / "findings/release_apk.txt").exists())
        self.assertEqual((self.proj / folder / "findings/release_apk.txt").read_text(encoding="utf-8"), "size=18264776\n")
        self.assertTrue((self.proj / folder / "findings/sub/e2e.txt").exists())

    def test_tracked_findings_are_left_to_the_stash(self):
        sh(self.proj, "add", "app.py")
        sh(self.proj, "commit", "-q", "-m", "start")
        self.write("findings/new.txt")                           # not ignored: git stash -u takes it
        self.assertEqual(o.put_away_reports(self.st, {"id": "M1.T1", "started_at": self.started})[1], [])
        self.assertTrue((self.proj / "findings/new.txt").exists())

    def test_a_task_without_a_start_time_moves_nothing(self):
        self.ignore_findings()
        self.write("findings/x.txt")
        self.assertEqual(o.put_away_reports(self.st, {"id": "M1.T1"}), ("", []))
        self.assertTrue((self.proj / "findings/x.txt").exists())

    def test_the_tasks_of_a_split_are_told_where_the_reports_went(self):
        note = o.reports_moved_note({"id": "M40.T4"}, ".orch/rolled-back/M40.T4-1", ["findings/release_apk.txt"])
        self.assertIn(".orch/rolled-back/M40.T4-1/", note)
        self.assertIn("findings/release_apk.txt", note)
        self.assertIn("lav rapporterne på ny", note)

    def test_the_move_sits_after_the_stash_in_the_give_up_path(self):
        src = Path(o.__file__).read_text(encoding="utf-8")
        stash = src.index('"stash", "push", "-u"')
        self.assertLess(stash, src.index("folder, moved = put_away_reports(st, task)"))


if __name__ == "__main__":
    unittest.main()
