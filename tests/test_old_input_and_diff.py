"""Keys typed before a question do not answer it, and files nobody reviews do not push new ones out of the diff."""
import queue
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import orchestrator as o  # noqa: E402


class OldInputTest(unittest.TestCase):
    def setUp(self):
        for name, val in (("notify", mock.Mock()), ("ANSWER_DIR", None), ("LOG_TEE", None)):
            p = mock.patch.object(o, name, val)
            p.start()
            self.addCleanup(p.stop)

    def answer(self, before):
        """The answer when `before` was read ahead of the question and "new" is typed once it is shown."""
        q = queue.Queue()
        for a in before:
            q.put(a)
        with mock.patch.object(o, "_STDIN_Q", q), mock.patch("builtins.print", side_effect=lambda *a, **k: q.put("new")):
            return o.ask("[c] commit / [q] stop: ")

    def test_old_input_is_not_the_answer(self):
        self.assertEqual(self.answer(["c", ""]), "new")

    def test_the_end_of_the_input_still_counts(self):
        self.assertEqual(self.answer([None]), "q")
        self.assertEqual(self.answer(["c", None]), "q")

    def test_the_first_question_empties_the_console(self):
        keys = list("c\r")
        console = SimpleNamespace(kbhit=lambda: bool(keys), getwch=lambda: keys.pop(0))
        for tty, left in ((False, ["c", "\r"]), (True, [])):   # piped input is not touched
            with mock.patch.object(o, "_STDIN_Q", None), mock.patch.dict(sys.modules, msvcrt=console), \
                 mock.patch.object(sys, "stdin", SimpleNamespace(isatty=lambda: tty)):
                o.drop_old_input()
            self.assertEqual(keys, left)

    def test_piped_input(self):
        code = ("import orchestrator as o; o.notify = lambda *a, **k: None; "
                "a = o.ask('1: '), o.ask('2: '); print(a)")
        r = subprocess.run([sys.executable, "-c", code], input="j\n", capture_output=True, text=True, encoding="utf-8",
                           cwd=Path(o.__file__).parent, timeout=60)
        self.assertIn("('j', 'q')", r.stdout, r.stderr)


class WorkDiffTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(d.cleanup)
        self.proj = Path(d.name)
        self.git("init")
        self.git("commit", "--allow-empty", "-m", "start")

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.proj), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                       check=True, capture_output=True)

    def diff(self):
        return o.work_diff(SimpleNamespace(proj=self.proj), "HEAD")

    def test_skipped_files_do_not_count(self):
        for i in range(25):
            (self.proj / f"a{i:02}.png").write_bytes(b"x")
        (self.proj / "b.txt").write_text("x" * 40000, encoding="utf-8")   # too big to send
        (self.proj / "z.py").write_text("NEW = 1\n", encoding="utf-8")
        d = self.diff()
        self.assertIn("## ny fil z.py\nNEW = 1", d)
        self.assertEqual(d.count("## ny fil"), 1)

    def test_at_most_20_files(self):
        for i in range(25):
            (self.proj / f"a{i:02}.py").write_text("x", encoding="utf-8")
        d = self.diff()
        self.assertEqual(d.count("## ny fil"), 20)
        self.assertIn("a19.py", d)


if __name__ == "__main__":
    unittest.main()
