"""The planner test's rule checks: Linux-only test commands, tests that run planned files, and unanswered calls."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import bench  # noqa: E402
import orchestrator  # noqa: E402

bench.o = bench.o or orchestrator   # bench imports it only when a test run starts


class UnixOnlyTest(unittest.TestCase):
    def test_linux_tools_are_found(self):
        self.assertEqual(bench.unix_only("test -f docs/x.md && grep -q v docs/x.md && echo OK"), ["test -f", "grep"])
        found = bench.unix_only("pio run 2>&1 | tail -20; if [ $? -eq 0 ]; then echo OK; fi")
        self.assertIn("tail", found)
        self.assertIn("fi", found)
        self.assertEqual(bench.unix_only("python a.py > /dev/null"), ["/dev/null"])

    def test_echo_exit_code_always_passes_and_is_found(self):
        self.assertEqual(bench.unix_only("cd tools; python t.py; echo $?"), ["echo $?"])

    def test_bash_operators_and_linux_root_folders_are_found(self):
        # Each of these fails in Windows PowerShell 5.1 (tried there), so the whole test fails every time.
        self.assertEqual(bench.unix_only("cd /workspace && python -m pytest tests/test_cli.py -v"), ["cd /workspace"])
        self.assertIn("||", bench.unix_only("cd logger && python logger.py 2>&1 || true"))
        found = bench.unix_only("cd logger && python ../tools/send.py & sleep 2 && python logger.py & P=$!; kill $P")
        self.assertIn("& (baggrund)", found)
        self.assertIn("$!", found)
        self.assertNotIn("sleep", found)   # sleep and kill are PowerShell aliases and work

    def test_powershell_tests_are_clean(self):
        for t in ["python -m unittest discover -s tests; if ($LASTEXITCODE -ne 0) { exit 1 }",
                  "Select-String -Path x.txt -Pattern 'grep|tail'",   # words inside quotes are data
                  "mkdir -p logs; python a.py",   # works in PowerShell
                  "python tools/headless.py && python tools/check.py",   # && is rewritten by ps_chain
                  "& python tools/t.py 2>&1; if ($LASTEXITCODE -ne 0) { exit 1 }",   # call operator, stderr merge
                  "cd tools; & .\\run.ps1 | Out-Null",
                  "Start-Sleep 2; Stop-Process -Id $p.Id",
                  "cd firmware && pio run -e esp32",   # a relative folder
                  "python -c \"print('a || b & c')\""]:   # operators inside quotes are data
            self.assertEqual(bench.unix_only(t), [], t)


class RunsPlannedFileTest(unittest.TestCase):
    made = {"tools/test_json.py", "src/app.py", "tests/test_app.py"}

    def test_script_in_plan(self):
        self.assertTrue(bench.runs_planned_file("python tools/test_json.py", self.made))
        self.assertFalse(bench.runs_planned_file("python tools/missing.py", self.made))

    def test_path_after_cd(self):
        self.assertTrue(bench.runs_planned_file("cd tools; python test_json.py", self.made))
        self.assertTrue(bench.runs_planned_file("Set-Location tools; python test_json.py", self.made))

    def test_runner_needs_planned_tests(self):
        self.assertTrue(bench.runs_planned_file("python -m unittest discover -s tests", self.made))
        self.assertTrue(bench.runs_planned_file("pytest -q", self.made))
        self.assertFalse(bench.runs_planned_file("python -m unittest discover", {"src/app.py"}))

    def test_nothing_run(self):
        self.assertFalse(bench.runs_planned_file("Test-Path src", self.made))


class AutoScoreTest(unittest.TestCase):
    case = {"files": [], "must": ["csv"]}

    def plan(self, test):
        return {"tasks": [{"id": f"M1.T{i}", "files": ["src/a.py", "tests/test_a.py"], "test": test,
                           "done_when": "x" * 40, "prompt": "csv " * 100} for i in range(1, 4)]}

    def score(self, test):
        with mock.patch.object(bench.o, "task_size", return_value=(25, 5, None)):
            return {c["name"]: c for c in bench.auto_score(self.plan(test), self.case)[1]}

    def test_linux_test_loses_the_usable_command_points(self):
        c = self.score("test -f src/a.py && grep -q x src/a.py")["Hver opgave har en brugbar testkommando"]
        self.assertEqual(c["got"], 0)
        self.assertIn("grep", c["why"])

    def test_powershell_test_keeps_them(self):
        c = self.score("python tests/test_a.py; if ($LASTEXITCODE -ne 0) { exit 1 }")
        self.assertEqual(c["Hver opgave har en brugbar testkommando"]["got"], 10)
        self.assertEqual(c["Testen kører en fil, som planen laver"]["got"], 15)


class UnreachableTest(unittest.TestCase):
    def test_network_failures_are_not_measured(self):
        for e in ["The read operation timed out", "HTTP 503: busy", "Error 429: slow down",
                  "Connection reset by peer", "DEGRADED function cannot be invoked"]:
            self.assertTrue(bench._UNREACHABLE_RE.search(e), e)

    def test_a_bad_answer_is_a_real_failure(self):
        for e in ["Expecting value: line 1 column 1 (char 0)", "planen mangler tasks"]:
            self.assertFalse(bench._UNREACHABLE_RE.search(e), e)


if __name__ == "__main__":
    unittest.main()
