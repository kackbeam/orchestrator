"""The guard ignores commits made outside the orchestrator while a task ran; it checks only
what is committed now (staged vs HEAD)."""
import json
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

    def commit(self, name, text, subject):
        (self.repo / "tests" / name).write_text(text, encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", subject)
        return git(self.repo, "rev-parse", "HEAD")

    def events(self, *events):
        self.st.logs = self.repo / ".orch" / "logs"
        self.st.logs.mkdir(parents=True, exist_ok=True)
        (self.st.logs / "T1-1.events.jsonl").write_text("\n".join(map(json.dumps, events)), encoding="utf-8")

    def note(self):
        with mock.patch.object(orchestrator, "say") as say:
            return orchestrator.foreign_commits_note(self.st, self.base, self.task), " ".join(c[0][0] for c in say.call_args_list)

    def test_a_commit_the_worker_made_is_checked(self):
        h = self.commit("test_helper.py", "x = 2\n", "T1: min egen commit")
        user = self.commit("test_other.py", "y = 1\n", "Brugerens egen test")
        self.events({"type": "tool_call", "callId": "a", "tool": "pwsh", "input": {"command": "git add -A; git commit -F msg.txt"}},
                    {"type": "tool_result", "callId": "a", "status": "completed", "result": f"[main {h[:7]}] T1\n 1 file changed"},
                    {"type": "tool_call", "callId": "b", "tool": "pwsh", "input": {"command": "git log -2"}},
                    {"type": "tool_result", "callId": "b", "status": "completed", "result": f"{user[:7]} Brugerens egen test"})
        base, said = self.note()
        self.assertEqual((base, self.task["worker_commits"], self.task["_outside"]), (h + "^", [h], ["tests/test_other.py"]))
        self.assertIn("workeren har selv committet", said)
        found = orchestrator.guard_check(self.st, self.task, base)
        self.assertTrue(any("test_helper.py" in f for f in found))
        self.assertEqual(orchestrator.changed_test_files(self.st, self.task, base), ["tests/test_helper.py"])   # not the user's
        own, foreign = orchestrator.milestone_commits(self.st, {"title": "M", "tasks": [self.task]}, self.base)
        self.assertEqual(([x[0] for x in own], [x[0] for x in foreign]), ([h], [user]))

    def test_found_by_the_message_in_claude_codes_log(self):
        h = self.commit("test_helper.py", "x = 2\n", "Ret hjaelperen i testen")
        self.events({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "a", "name": "Bash",
                                                                  "input": {"command": 'git commit -qam "Ret hjaelperen i testen"'}}]}},
                    {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "a", "content": ""}]}})
        self.assertEqual(self.note()[0], h + "^")

    def test_worker_change_outside_task_files_is_still_caught(self):
        (self.repo / "tests" / "test_helper.py").write_text("x = 3\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        with mock.patch.object(orchestrator, "say") as say:
            gbase = orchestrator.foreign_commits_note(self.st, self.base)
        say.assert_not_called()   # no outside commits: nothing to report
        found = orchestrator.guard_check(self.st, self.task, gbase)
        self.assertTrue(any("test_helper.py" in f for f in found))


class WeakTestTest(unittest.TestCase):
    def test_test_file_names(self):
        for f in ("tests/a.py", "test_a.py", "src/app.test.ts", "src/__tests__/a.ts", "pkg/foo_test.go", "spec/foo_spec.rb",
                  "foo.spec.js", "FooTests.cs", "app/src/test/java/FooTest.kt"):
            self.assertTrue(orchestrator.is_test(f), f)
        for f in ("src/latest.cs", "contest.py", "src/app.ts", "inspect.js", "docs/testing.md"):
            self.assertFalse(orchestrator.is_test(f), f)

    def test_tests_that_are_off_or_check_nothing(self):
        weak = orchestrator.WEAK_TEST_RE.search
        for l in ("    pytest.skip('no device')", "@pytest.mark.skip(reason='x')", "@unittest.skip('later')", "        self.skipTest('x')",
                  "    assert True", "    assert True  # ok", "  it.skip('x', () => {})", "xit('a')", "  @Disabled", "    t.Skip()",
                  "    self.assertTrue(True)", "  expect(true).toBe(true)"):
            self.assertTrue(weak(l), l)
        for l in ("@unittest.skipUnless(NODE, 'no node')", "@pytest.mark.skipif(sys.platform == 'win32')", "    assert True == ok(x)",
                  "    assert result is True", "    sys.exit(0)", "  exit('x')", "    skipped = 3", "    self.assertTrue(ok)"):
            self.assertFalse(weak(l), l)


if __name__ == "__main__":
    unittest.main()
