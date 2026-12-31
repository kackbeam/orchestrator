"""A correction to a proposed milestone: the planner sees its own proposal and every correction so far."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import orchestrator as o  # noqa: E402


def proposal(title, prompt):
    return {"goal_complete": False, "title": title, "rationale": "why", "wishes": [],
            "tasks": [{"id": "M2.T1", "title": "Clock", "prompt": prompt, "files": ["clock.gd"], "test": "run-test",
                       "done_when": "clock=ok"}]}


class Correction(unittest.TestCase):
    def run_loop(self, answers, plans):
        st = SimpleNamespace(data={"goal": "g", "milestones": []}, dir=Path("."), save=mock.Mock())
        st.current = lambda: next((m for m in st.data["milestones"] if m["status"] != "done"), None)
        quiet = [mock.patch.object(o, n) for n in ("say", "import_scores", "show_milestone", "check_reload", "notify")]
        for p in quiet:
            p.start()
            self.addCleanup(p.stop)
        with mock.patch("milestone_test.wait"), mock.patch.object(o, "check_pause", return_value=False), \
                mock.patch.object(o, "project_context", return_value="CONTEXT"), \
                mock.patch.object(o, "wishes_load", return_value=[]), \
                mock.patch.object(o, "ask", side_effect=answers), \
                mock.patch.object(o, "pcall", side_effect=plans) as pc:
            o.cmd_run(st, SimpleNamespace(name="x"))
        return st, [c.args[3] for c in pc.call_args_list]

    def test_the_planner_sees_its_proposal_and_all_corrections(self):
        st, sent = self.run_loop(["use 50 steps", "no moon", "q"],
                                 [proposal("M2 first", "PROMPT-A"), proposal("M2 second", "PROMPT-B"),
                                  proposal("M2 third", "PROMPT-C")])
        self.assertEqual(len(sent), 3)
        self.assertNotIn("PREVIOUS PROPOSAL", sent[0])
        for part in ("M2 first", "PROMPT-A", "run-test", "clock=ok", "use 50 steps"):
            self.assertIn(part, sent[1])
        self.assertNotIn("EARLIER CORRECTIONS", sent[1])
        self.assertIn("PROMPT-B", sent[2])          # the newest proposal, not the first one
        self.assertNotIn("PROMPT-A", sent[2])
        self.assertLess(sent[2].index("use 50 steps"), sent[2].index("no moon"))
        self.assertIn("EARLIER CORRECTIONS", sent[2])
        self.assertEqual([m["title"] for m in st.data["milestones"]], ["M2 third"])
        self.assertEqual(st.data["milestones"][0]["feedback"], ["use 50 steps", "no moon"])

    def test_bookkeeping_is_not_sent(self):
        m = {"title": "M2", "rationale": "", "tasks": [{"id": "a", "prompt": "p", "status": "pending", "attempts": 0}]}
        text = o.previous_proposal(m, "x")
        self.assertNotIn("attempts", text)
        self.assertNotIn("pending", text)

    def test_a_first_plan_has_no_feedback(self):
        st, _ = self.run_loop(["q"], [proposal("M2 first", "PROMPT-A")])
        self.assertNotIn("feedback", st.data["milestones"][0])


if __name__ == "__main__":
    unittest.main()
