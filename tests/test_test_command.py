"""A test command that PowerShell cannot run is repaired before the worker starts, not after three failed attempts."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("ORCH_WEB", "0")
import orchestrator as o  # noqa: E402

NEXT = "; if ($LASTEXITCODE -ne 0) { exit 1 }; "
PROSE = ("To umiddelbare efterfølgende kørsler af python tools/test_e2e.py med separate logs under .tmp, "
         "sammenligning af afvigelsen, derefter rettelse og fornyet to-kørselskontrol.")
MIXED = ("python tools/test_unit.py && python tools/test_e2e.py "
         "(mindst to på hinanden følgende beståede kørsler plus én kold start)")


class Chain(unittest.TestCase):
    def test_and_between_programs(self):
        self.assertEqual(o.ps_chain("python a.py && python b.py"), "python a.py" + NEXT + "python b.py")
        self.assertEqual(o.ps_chain("python a.py && python b.py && git status"),
                         "python a.py" + NEXT + "python b.py" + NEXT + "git status")

    def test_a_cmdlet_does_not_set_the_exit_code(self):
        self.assertEqual(o.ps_chain("cd tools && python b.py"), "cd tools; if (-not $?) { exit 1 }; python b.py")

    def test_an_answer_only_command_can_fail(self):
        self.assertEqual(o.ps_chain("python a.py && Test-Path x.txt"),
                         "python a.py" + NEXT + "if (-not (Test-Path x.txt)) { exit 1 }")

    def test_quotes_and_brackets_are_left_alone(self):
        for t in ['cmd /c "a && b"', "python -c 'x && y'", "if ($x) { a && b }", "python a.py", "a &&", "",
                  'python -c "print(`"&&`")"']:
            self.assertEqual(o.ps_chain(t), t)

    def test_twice_is_the_same_as_once(self):
        once = o.ps_chain("python a.py && python b.py")
        self.assertEqual(o.ps_chain(once), once)


class Project(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.proj = Path(tmp.name)
        for a in (["init", "-q"], ["config", "user.email", "t@example.com"], ["config", "user.name", "t"],
                  ["commit", "-q", "--allow-empty", "-m", "start"]):
            subprocess.run(["git", *a], cwd=self.proj, check=True, capture_output=True)
        (self.proj / ".orch" / "logs").mkdir(parents=True)
        for name, rc in (("ok.py", 0), ("bad.py", 3)):
            (self.proj / name).write_text(f"print('{name}'); raise SystemExit({rc})", encoding="utf-8")
        self.st = o.State(self.proj)
        self.task = {"id": "M1.T1", "title": "t", "prompt": "p", "files": [], "done_when": "d", "test": "python ok.py",
                     "status": "pending", "attempts": 0}
        self.st.data = {"goal": "g", "milestones": [{"title": "m", "status": "approved", "tasks": [self.task]}]}
        self.st.save()
        self.said = []
        p = mock.patch.object(o, "say", side_effect=lambda *a, **k: self.said.append(" ".join(map(str, a))))
        p.start()
        self.addCleanup(p.stop)

    def planner(self, *answers):
        pl = mock.Mock()
        pl.name, pl.context = "test", None
        pl.call.side_effect = [a if isinstance(a, Exception) else {"test": a} for a in answers]
        return pl

    def saved_test(self):
        return json.loads(self.st.file.read_text(encoding="utf-8"))["milestones"][0]["tasks"][0]["test"]


class RealPowerShell(Project):
    def run_cmd(self, test):
        return o.exec_test(self.st, {"id": "M1.T9", "attempts": 1, "test": test}, "test")

    def test_chain_runs_and_stops_at_the_first_failure(self):
        ok, out = self.run_cmd("python ok.py && python ok.py")
        self.assertTrue(ok, out)
        self.assertEqual(out.count("ok.py"), 2)
        ok, out = self.run_cmd("python bad.py && python ok.py")
        self.assertFalse(ok)
        self.assertNotIn("ok.py", out)
        self.assertFalse(self.run_cmd("python ok.py && python bad.py")[0])

    def test_chain_after_a_cmdlet(self):
        self.assertTrue(self.run_cmd("cd . && python ok.py")[0])
        self.assertFalse(self.run_cmd("python ok.py && Test-Path findes_ikke.txt")[0])

    def test_chain_inside_a_wrapper(self):
        self.assertTrue(self.run_cmd('powershell -Command "python ok.py && python ok.py"')[0])

    def test_problem_finds_prose(self):
        self.assertIn('"To"', o.test_problem(self.st, PROSE))
        self.assertIn('"mindst"', o.test_problem(self.st, MIXED))
        self.assertTrue(o.test_problem(self.st, "python ok.py; findings/x.txt"))
        self.assertTrue(o.test_problem(self.st, "python ok.py || exit 1"))
        self.assertTrue(o.test_problem(self.st, ""))

    def test_problem_accepts_real_commands(self):
        for t in ["python ok.py", "python ok.py && python bad.py", r"python tools\not_written_yet.py --check",
                  r".\not_written_yet.ps1", "function f { 1 }; f", "Test-Path a.txt",
                  "1..2 | ForEach-Object { python ok.py; if ($LASTEXITCODE -ne 0) { exit 1 } }",
                  "python -c \"import pathlib; assert 'æøå', 'nej'; print('OK: en+da')\""]:
            self.assertEqual(o.test_problem(self.st, t), "", t)

    def test_problem_runs_nothing(self):
        o.test_problem(self.st, "Set-Content made.txt x")
        self.assertFalse((self.proj / "made.txt").exists())

    def test_problem_finds_a_change_git_never_shows(self):
        (self.proj / ".gitignore").write_text("findings/\n", encoding="utf-8")
        for t in ["$s = @(git status --porcelain -- findings/report.txt); if ($s.Count -eq 0) { exit 1 }",
                  "$b = 'HEAD'; if (-not (git diff --name-only $b -- 'findings/report.txt')) { exit 1 }"]:
            why = o.test_problem(self.st, t)
            self.assertIn('"findings/report.txt"', why, t)
            self.assertIn(".gitignore", why)

    def test_problem_leaves_other_git_commands_alone(self):
        (self.proj / ".gitignore").write_text("findings/\n", encoding="utf-8")
        (self.proj / "findings").mkdir()
        (self.proj / "findings" / "kept.txt").write_text("x", encoding="utf-8")
        subprocess.run(["git", "add", "-f", "findings/kept.txt"], cwd=self.proj, check=True, capture_output=True)
        for t in ["git status --porcelain -- ok.py", "git diff --name-only HEAD -- findings/kept.txt", "git diff --check",
                  "git diff --no-index findings/a.txt findings/b.txt", "git status --ignored -- findings/report.txt",
                  "if (git ls-files -- findings/report.txt) { exit 1 }", "$f = 'ok.py'; git diff HEAD -- $f",
                  "Test-Path findings/report.txt"]:
            self.assertEqual(o.test_problem(self.st, t), "", t)

    def test_a_git_that_does_not_answer_does_not_stop_the_task(self):
        with mock.patch.object(o, "git_ignores", side_effect=subprocess.TimeoutExpired("git", 20)):
            self.assertEqual(o.test_problem(self.st, "git status -- ok.py"), "")

    def test_a_check_that_fails_does_not_stop_the_task(self):
        with mock.patch.object(o, "run_capped", return_value=(None, "", "")):
            self.assertEqual(o.test_problem(self.st, PROSE), "")
        with mock.patch.object(o, "run_capped", side_effect=OSError("nej")):
            self.assertEqual(o.test_problem(self.st, PROSE), "")


class BeforeTheWorker(Project):
    def test_a_good_test_asks_nobody(self):
        pl = self.planner()
        o.ready_test(self.st, pl, self.task)
        pl.call.assert_not_called()

    def test_and_is_repaired_without_the_planner(self):
        self.task["test"] = "python ok.py && python ok.py"
        pl = self.planner()
        o.ready_test(self.st, pl, self.task)
        pl.call.assert_not_called()
        self.assertEqual(self.saved_test(), "python ok.py" + NEXT + "python ok.py")

    def test_prose_goes_back_to_the_planner(self):
        self.task["test"] = PROSE
        pl = self.planner("python ok.py && python ok.py")
        o.ready_test(self.st, pl, self.task)
        self.assertEqual(self.saved_test(), "python ok.py" + NEXT + "python ok.py")
        self.assertIn(PROSE, pl.call.call_args.args[1])

    def test_a_new_command_that_can_never_pass_is_sent_back_too(self):
        (self.proj / ".gitignore").write_text("findings/\n", encoding="utf-8")
        self.task["test"] = PROSE
        pl = self.planner("if (-not (git status --porcelain -- findings/r.txt)) { exit 1 }", "python ok.py")
        o.ready_test(self.st, pl, self.task)
        self.assertEqual(self.saved_test(), "python ok.py")
        self.assertIn(".gitignore", pl.call.call_args.args[1])

    def test_every_prompt_that_asks_for_a_test_has_the_rules(self):
        for system in (o.PLANNER_SYSTEM, o.REVIEW_SYSTEM, o.TEST_FIX_SYSTEM):
            self.assertIn(o.TEST_COMMAND_RULES, system)
            self.assertNotIn("{TEST_RULES}", system)
        self.assertIn("{ exit 1 }", o.TEST_FIX_SYSTEM)

    def test_a_bad_answer_is_asked_about_once_more_only(self):
        self.task["test"] = PROSE
        pl = self.planner("Kør testen", "Kør testen igen", "for mange")
        o.ready_test(self.st, pl, self.task)
        self.assertEqual(pl.call.call_count, 2)
        o.ready_test(self.st, pl, self.task)   # after a restart
        self.assertEqual(pl.call.call_count, 2)

    def test_the_planner_can_insist(self):
        self.task["test"] = "værktøj_opgaven_installerer --version"
        pl = self.planner(self.task["test"])
        o.ready_test(self.st, pl, self.task)
        self.assertEqual(pl.call.call_count, 1)
        self.assertEqual(self.task["test"], "værktøj_opgaven_installerer --version")

    def test_a_planner_that_is_down_does_not_stop_the_task(self):
        self.task["test"] = PROSE
        o.ready_test(self.st, self.planner(RuntimeError("nede")), self.task)
        self.assertEqual(self.task["test"], PROSE)
        self.assertNotIn("test_asked", self.task)   # ask again next time


class Retry(Project):
    def run_task(self, fixed):
        """The first test fails until the planner's review has answered "retry"."""
        self.task["test"] = "python bad.py"
        notes = []

        def work(st, task, note=""):
            notes.append(note)
            (self.proj / f"work{len(notes)}.txt").write_text("x", encoding="utf-8")
            return "RESULTAT: ok"
        rvs = [{"action": "retry", "reason": "r", "note_to_worker": "prøv igen", "new_tasks": [], **fixed},
               {"action": "skip", "reason": "r", "note_to_worker": "", "new_tasks": []}]
        with mock.patch.object(o, "run_worker", side_effect=work), mock.patch.object(o, "review_failure", side_effect=rvs), \
                mock.patch.object(o, "review_test_failure", return_value=""), mock.patch.object(o, "auto_find_cause"), \
                mock.patch.object(o, "guard_check", return_value=[]), mock.patch.object(o, "review_test", return_value=[]), \
                mock.patch.object(o, "is_cloud", return_value=False), mock.patch.object(o, "on_claude", return_value=False), \
                mock.patch.object(o, "CLOUD", False):
            o.execute_task(self.st, None, {"tasks": [self.task]}, self.task)
        return notes

    def test_the_planner_can_mend_the_test(self):
        notes = self.run_task({"fixed_test": "python ok.py && python ok.py"})
        self.assertEqual(self.task["status"], "done")
        self.assertEqual(self.saved_test(), "python ok.py" + NEXT + "python ok.py")
        self.assertIn("prøv igen", notes[-1])
        self.assertIn("Testkommandoen var forkert", notes[-1])

    def test_without_a_new_test_the_old_one_stays(self):
        notes = self.run_task({})
        self.assertEqual((self.task["status"], self.saved_test()), ("skipped", "python bad.py"))
        self.assertEqual(notes[-1], "prøv igen")

    def test_a_new_test_that_cannot_run_is_not_used(self):
        self.run_task({"fixed_test": PROSE})
        self.assertEqual(self.saved_test(), "python bad.py")

    def test_the_answer_may_leave_it_out(self):
        self.assertIn("fixed_test", o.REVIEW_SCHEMA["properties"])
        self.assertNotIn("fixed_test", o.REVIEW_SCHEMA["required"])


if __name__ == "__main__":
    unittest.main()
