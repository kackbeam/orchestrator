"""The cheat guard settles the clear cases itself and asks the user about the rest."""
import subprocess, sys, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import orchestrator as o

FOUND = ["testfil ændret, men står ikke i opgavens filer: tests/test_b.py"]


def answer(verdict="commit", confidence="høj", message="Fjern det.", **kw):
    return {"verdict": verdict, "confidence": confidence, "summary": "Fint [nok].", "reasons": ["a"], "message_to_worker": message, **kw}


class GuardAutoTest(unittest.TestCase):
    def setUp(self):
        self.st, self.task = SimpleNamespace(proj=Path(".")), {"id": "M1.T1", "title": "x"}

    def run_it(self, *replies, planner="deepseek", said="q", found=FOUND, diff="+x", env=""):
        """The guard's decision. replies: one per judge call; an exception is raised."""
        replies = list(replies)
        def reply(*a, **k):
            r = replies.pop(0) if replies else RuntimeError("nede")
            if isinstance(r, Exception):
                raise r
            return r
        self.claude, self.planner, self.ask = mock.Mock(side_effect=reply), mock.Mock(side_effect=reply), mock.Mock(return_value=said)
        p = SimpleNamespace(name=planner, call=self.planner)
        with mock.patch.multiple(o, ACTIVE_PLANNER=p, claude_cli_call=self.claude, ClaudePlanner=mock.Mock(side_effect=RuntimeError("ingen nøgle")),
                                 ask=self.ask, say=mock.Mock(), git=mock.Mock(return_value=diff), print=mock.Mock(), create=True), \
                mock.patch.dict(o.os.environ, {"ORCH_GUARD_AUTO": env}):
            return o.guard_prompt(self.st, self.task, found, "HEAD")

    def test_a_sure_judge_decides(self):
        self.assertEqual(self.run_it(answer()), ("commit", ""))
        self.ask.assert_not_called()
        act, note = self.run_it(answer("send_back", message="Fjern mocken [nu]"))
        self.assertEqual(act, "retry")
        self.assertIn("Fjern mocken (nu)", note)
        self.assertIn("DeepSeek", note)
        self.ask.assert_not_called()
        self.assertEqual([(g["act"], g["auto"], g["by"]) for g in self.task["guard"]], [("commit", True, "DeepSeek"), ("retry", True, "DeepSeek")])

    def test_the_user_decides_in_doubt(self):
        for a, kw in ((answer(confidence="middel"), {}), (answer(confidence="helt sikker"), {}), (answer("stop"), {}),
                      (answer("send_back", message=""), {}), (answer(), {"diff": "x" * (o.GUARD_DIFF_MAX + 1)}),
                      (answer(), {"found": ["testfil slettet, men står ikke i opgavens filer: tests/a.py"]}),
                      (answer(), {"found": [f'tests/a.py: {o.GUARD_WEAK}: "assert True"']})):
            self.task.pop("guard", None)
            self.assertEqual(self.run_it(a, **kw)[0], "quit", (a, list(kw)))
            self.ask.assert_called_once()
            self.assertIn("DeepSeek anbefaler", self.ask.call_args[0][0])
            self.assertFalse(self.task["guard"][0]["auto"])

    def test_a_turned_off_test_can_still_be_sent_back(self):
        self.assertEqual(self.run_it(answer("send_back"), found=[f"tests/a.py: {o.GUARD_WEAK}"])[0], "retry")
        self.ask.assert_not_called()

    def test_asks_after_two_send_backs(self):
        for _ in range(o.GUARD_AUTO_BACK):
            self.assertEqual(self.run_it(answer("send_back"))[0], "retry")
            self.ask.assert_not_called()
        self.assertEqual(self.run_it(answer("send_back"), said="m")[0], "retry")
        self.ask.assert_called_once()
        self.assertEqual(self.run_it(answer())[0], "commit")   # an approval is still its own to give

    def test_claude_judges_for_a_local_planner(self):
        self.assertEqual(self.run_it(answer(), planner="local")[0], "commit")
        self.planner.assert_not_called()
        self.assertEqual(self.task["guard"][0]["by"], "Claude")
        # Claude is down: the local planner only recommends
        self.assertEqual(self.run_it(RuntimeError("nede"), answer(), planner="local", said="c")[0], "commit")
        self.ask.assert_called_once()
        self.assertFalse(self.task["guard"][-1]["auto"])

    def test_no_judge_or_a_useless_answer_asks_the_user(self):
        for replies in ((), ({"verdict": "ja"}, "tekst"), ([],)):
            self.assertEqual(self.run_it(*replies)[0], "quit")
            self.ask.assert_called_once()
            self.assertIn("[a] send til DeepSeek", self.ask.call_args[0][0])

    def test_claude_takes_over_when_the_planner_is_down(self):
        self.assertEqual(self.run_it(RuntimeError("nede"), answer())[0], "commit")
        self.assertEqual(self.task["guard"][0]["by"], "Claude")

    def test_turned_off_it_asks_every_time(self):
        self.assertEqual(self.run_it(answer(), env="0")[0], "quit")
        self.planner.assert_not_called()
        self.ask.assert_called_once()

    def test_the_users_own_files_are_not_judged(self):
        git = lambda *a: subprocess.run(["git", "-C", d, *a], capture_output=True, text=True, encoding="utf-8", check=True).stdout
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            git("init", "-q")
            git("config", "user.email", "t@example.invalid"); git("config", "user.name", "t")
            git("commit", "-q", "--allow-empty", "-m", "start")
            for f in ("Mine.py", "Theirs.py"):
                (Path(d) / f).write_text("x = 1\n", encoding="utf-8")
            git("add", "-A")
            judge = mock.Mock(return_value=answer())
            with mock.patch.multiple(o, say=mock.Mock(), guard_judges=lambda: [("J", judge, True)]):
                o.guard_analyse(SimpleNamespace(proj=Path(d)), {**self.task, "_outside": ["theirs.py"]}, FOUND, "HEAD")
        self.assertIn("Mine.py", judge.call_args[0][1])
        self.assertNotIn("Theirs.py", judge.call_args[0][1])


if __name__ == "__main__":
    unittest.main()
