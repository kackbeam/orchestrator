"""💡 sheet: the planner makes a wish precise before it is sent."""
import json, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import orchestrator as orch
import webview

ANSWER = {"wish": "Tilføj en knap\n  på Log-siden.", "assumptions": ["PDF i A4", "", "Kun i dag"], "questions": ["Skal billeder med?"]}


class WishDraft(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.st = orch.State(tmp.name)
        self.st.data = {"goal": "En vejr-app", "milestones": []}
        self.dir = Path(tmp.name) / ".orch"
        self.dir.mkdir(exist_ok=True)
        for target, name, new in ((webview, "ask_planner", mock.Mock()), (webview, "_exclude", mock.Mock()),
                                  (orch, "say", mock.Mock()), (orch, "DeepSeekPlanner", mock.Mock())):
            p = mock.patch.object(target, name, new)
            setattr(self, name, p.start())
            self.addCleanup(p.stop)

    def state(self):
        return webview.planner_tip_state(self.dir, "WISHES_DRAFT.json")

    def answer(self, **kw):
        with mock.patch.object(orch, "pcall", **kw) as m:
            orch.cmd_wish_draft(self.st, "deepseek")
        return m

    def test_from_button_to_proposal(self):
        self.assertIsNone(webview.wish_draft(self.dir, {"text": " udskriv \n loggen ", "id": "abc"}))
        self.assertEqual((self.state()["status"], self.state()["text"]), ("working", "udskriv loggen"))
        self.ask_planner.assert_called_once_with(self.dir, "--wish-draft")
        m = self.answer(return_value=ANSWER)
        self.assertIn("udskriv loggen", m.call_args[0][3])
        d = self.state()
        self.assertEqual((d["status"], d["wish"], d["wish_id"]), ("done", "Tilføj en knap på Log-siden.", "abc"))
        self.assertEqual((d["assumptions"], d["questions"]), (["PDF i A4", "Kun i dag"], ["Skal billeder med?"]))
        self.assertEqual(webview.wishes_state(self.dir), [])   # nothing is sent before the user says so

    def test_empty_wish_and_double_click(self):
        self.assertTrue(webview.wish_draft(self.dir, {"text": "  "}))
        self.assertIsNone(webview.wish_draft(self.dir, {"text": "a"}))
        self.assertTrue(webview.wish_draft(self.dir, {"text": "b"}))
        self.assertEqual(self.ask_planner.call_count, 1)

    def test_a_dropped_draft_does_not_come_back(self):
        webview.wish_draft(self.dir, {"text": "a"})

        def drop_meanwhile(*a, **k):
            webview.wish_draft(self.dir, {"drop": True})
            return ANSWER
        self.answer(side_effect=drop_meanwhile)
        self.assertIsNone(self.state())

    def test_planner_fails(self):
        for kw in ({"side_effect": RuntimeError("ingen forbindelse")}, {"return_value": {"wish": " "}}, {"return_value": None}):
            webview.wish_draft(self.dir, {"text": "a"})
            self.answer(**kw)
            self.assertEqual(self.state()["status"], "error")
            self.assertTrue(self.state()["error"])

    def test_planner_cannot_be_started(self):
        self.ask_planner.side_effect = OSError("væk")
        self.assertIn("kunne ikke startes", webview.wish_draft(self.dir, {"text": "a"}))
        self.assertIsNone(self.state())

    def test_the_draft_file_is_covered_by_the_ignore_rule(self):
        webview.wish_draft(self.dir, {"text": "a"})
        self.assertEqual(self._exclude.call_args[0][1], ".orch/WISHES*")
        self.assertTrue((self.dir / "WISHES_DRAFT.json").exists())


if __name__ == "__main__":
    unittest.main()
