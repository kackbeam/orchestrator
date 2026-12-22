"""🧭 Question sheet: the planner recommends an answer; the user still gives it."""
import json, os, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import orchestrator as orch
import webview

NO_CHANGE = ("M1.T1: ingen ændringer, men testen bestod. [r] prøv igen / [d] godkend som færdig / [q] stop"
             " / eller skriv en besked til workeren: ")
ANSWER = {"explanation": "Alt er lavet.", "choice": "[D]", "recommendation": "Godkend.", "answer_text": ""}


class QuestionAdvice(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.st = orch.State(tmp.name)
        self.st.data = {"goal": "En vejr-app", "milestones": [
            {"title": "Start", "status": "approved", "tasks": [
                {"id": "M1.T1", "title": "Vis vejret", "status": "pending", "attempts": 2, "prompt": "Lav forsiden"}]}]}
        self.dir = Path(tmp.name) / ".orch"
        (self.dir / "logs").mkdir(parents=True, exist_ok=True)
        (self.dir / "logs" / "M1.T1-2.out.txt").write_text("Allerede committet", encoding="utf-8")
        (self.dir / "RUN.json").write_text(json.dumps({"pid": os.getpid(), "started": time.time()}), encoding="utf-8")
        for target, name, new in ((webview, "ask_planner", mock.Mock()), (webview, "_exclude", mock.Mock()),
                                  (webview, "run_alive", mock.Mock(return_value=True)),
                                  (orch, "git", mock.Mock(return_value="")),
                                  (orch, "say", mock.Mock()), (orch, "DeepSeekPlanner", mock.Mock())):
            p = mock.patch.object(target, name, new)
            setattr(self, name, p.start())
            self.addCleanup(p.stop)
        self.question(NO_CHANGE, 100.5)

    def question(self, text, asked):
        (self.dir / "QUESTION.json").write_text(json.dumps(
            {"text": text, "push": "Venter", "asked": asked, "pid": os.getpid()}), encoding="utf-8")

    def state(self):
        return webview.project_state(self.dir)["question_advice"]

    def answer(self, **kw):
        with mock.patch.object(orch, "pcall", **kw) as m:
            orch.cmd_question_advice(self.st, "deepseek")
        return m

    def test_from_button_to_recommendation(self):
        self.assertIsNone(self.state())
        self.assertIsNone(webview.question_advice(self.dir, {"asked": 100.5, "note": " er den\n færdig? "}))
        self.ask_planner.assert_called_once_with(self.dir, "--question-advice")
        self.assertEqual(self.state()["status"], "working")
        user = self.answer(return_value=ANSWER).call_args[0][3]
        for part in ("d = godkend som færdig", "Lav forsiden", "Allerede committet", "er den færdig?"):
            self.assertIn(part, user)
        a = self.state()
        self.assertEqual((a["status"], a["choice"], a["recommendation"]), ("done", "d", "Godkend."))
        self.assertFalse((self.dir / "SVAR.txt").exists())   # it never answers for the user

    def test_double_click_and_replaced_question(self):
        self.assertIsNone(webview.question_advice(self.dir, {"asked": 100.5}))
        self.assertTrue(webview.question_advice(self.dir, {"asked": 100.5}))
        self.assertTrue(webview.question_advice(self.dir, {"asked": 99}))
        self.assertEqual(self.ask_planner.call_count, 1)

    def test_old_advice_is_not_shown_for_a_new_question(self):
        webview.question_advice(self.dir, {})
        self.answer(return_value=ANSWER)
        self.question(NO_CHANGE, 200.5)
        self.assertIsNone(self.state())

    def test_answered_meanwhile(self):
        webview.question_advice(self.dir, {})
        (self.dir / "QUESTION.json").unlink()
        self.answer(return_value=ANSWER).assert_not_called()
        self.assertIsNone(self.state())
        self.assertTrue(webview.question_advice(self.dir, {}))

    def test_unknown_choice_and_text_where_none_is_read(self):
        self.question("Milepælen er færdig. Planlæg næste? [j] ja / [q] stop: ", 100.5)
        webview.question_advice(self.dir, {})
        self.answer(return_value={**ANSWER, "choice": "x", "answer_text": "Lav mere"})
        self.assertEqual((self.state()["choice"], self.state()["answer_text"]), ("", ""))

    def test_planner_fails_and_can_be_asked_again(self):
        for kw in ({"side_effect": RuntimeError("ingen forbindelse")}, {"return_value": None}, {"return_value": {}}):
            self.assertIsNone(webview.question_advice(self.dir, {}))
            self.answer(**kw)
            self.assertEqual(self.state()["status"], "error")

    def test_options(self):
        self.assertEqual([k for k, _ in orch.question_options(NO_CHANGE)], ["r", "d", "q"])
        self.assertEqual(orch.question_options("Skriv en besked, 's' = spring over, 'q' = stop: "),
                         [("s", "spring over"), ("q", "stop")])


if __name__ == "__main__":
    unittest.main()
