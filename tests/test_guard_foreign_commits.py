"""The guard ignores commits made outside the orchestrator while a task ran; it checks only
what is committed now (staged vs HEAD)."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import orchestrator  # noqa: E402


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          check=True).stdout.strip()


class ForeignCommitsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.email", "t@example.invalid")
        git(self.repo, "config", "user.name", "t")
        (self.repo / "tests").mkdir()
        (self.repo / "tests" / "test_helper.py").write_text("x = 1\n", encoding="utf-8")
        (self.repo / "tests" / "test_task.py").write_text("assert True\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "start")
        self.base = git(self.repo, "rev-parse", "HEAD")
        self.st = SimpleNamespace(proj=self.repo)
        self.task = {"id": "T1", "files": ["tests/test_task.py"], "test": "python tests/test_task.py"}

    def tearDown(self):
        self.tmp.cleanup()

    def test_outside_commit_is_ignored_but_named(self):
        # Someone else changes a test file and commits it while the task runs ...
        (self.repo / "tests" / "test_helper.py").write_text("x = 2\n", encoding="utf-8")
        git(self.repo, "commit", "-q", "-am", "udefra: ny hjaelper")
        # ... and the worker changes only its own file.
        (self.repo / "tests" / "test_task.py").write_text("assert 1 == 1\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        with mock.patch.object(orchestrator, "say") as say:
            gbase = orchestrator.foreign_commits_note(self.st, self.base)
        self.assertEqual(gbase, "HEAD")
        self.assertIn("udefra: ny hjaelper", say.call_args[0][0])
        self.assertEqual(orchestrator.guard_check(self.st, self.task, gbase), [])
        # The old comparison with the task's base flags the outside commit.
        self.assertTrue(any("test_helper.py" in f
                            for f in orchestrator.guard_check(self.st, self.task, self.base)))

    def test_worker_change_outside_task_files_is_still_caught(self):
        (self.repo / "tests" / "test_helper.py").write_text("x = 3\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        with mock.patch.object(orchestrator, "say") as say:
            gbase = orchestrator.foreign_commits_note(self.st, self.base)
        say.assert_not_called()   # no outside commits: nothing to report
        found = orchestrator.guard_check(self.st, self.task, gbase)
        self.assertTrue(any("test_helper.py" in f for f in found))


if __name__ == "__main__":
    unittest.main()
