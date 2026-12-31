"""A milestone plan with Linux-only test commands goes back to the planner once, with the list of what is wrong."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import orchestrator as o  # noqa: E402

PS = "python tools/check.py; if ($LASTEXITCODE -ne 0) { exit 1 }"
BASH = "test -f docs/x.md && grep -q v docs/x.md"


def plan(*tests):
    return {"goal_complete": False, "title": "M1", "rationale": "r", "wishes": [],
            "tasks": [{"id": f"M1.T{i}", "title": "t", "prompt": "p", "done_when": "d", "files": ["a.py"], "test": t}
                      for i, t in enumerate(tests, 1)]}


class PlanMilestone(unittest.TestCase):
    def run_plan(self, *answers):
        planner = mock.Mock()
        planner.name = "x"
        planner.call.side_effect = list(answers)
        st = mock.Mock()
        st.data = {"milestones": []}
        said = []
        with mock.patch.multiple(o, say=mock.Mock(side_effect=lambda s: said.append(s)), PLANNER_EFFORT="",
                                 project_context=mock.Mock(return_value="CTX"), WORKER="local", CLOUD=None), \
                mock.patch.object(o, "wishes_load", return_value=[]), mock.patch.object(o, "wishes_proposed"):
            m = o.plan_milestone(st, planner)
        return m, planner, "\n".join(said)

    def test_clean_plan_needs_one_call(self):
        m, planner, _ = self.run_plan(plan(PS, PS))
        self.assertEqual(planner.call.call_count, 1)
        self.assertEqual(m["tasks"][0]["test"], PS)

    def test_linux_tests_are_sent_back_and_the_fix_is_used(self):
        m, planner, said = self.run_plan(plan(PS, BASH), plan(PS, PS))
        self.assertEqual(planner.call.call_count, 2)
        second = planner.call.call_args_list[1].args[1]
        self.assertIn("M1.T2: test -f, grep", second)
        self.assertIn("YOUR PREVIOUS PROPOSAL", second)
        self.assertEqual([t["test"] for t in m["tasks"]], [PS, PS])
        self.assertIn("testene er rettet", said)

    def test_an_unfixed_answer_keeps_the_first_plan_and_says_so(self):
        m, planner, said = self.run_plan(plan(PS, BASH), plan(BASH, BASH))
        self.assertEqual(planner.call.call_count, 2)
        self.assertEqual(m["tasks"][1]["test"], BASH)
        self.assertIn("rettede ikke testene", said)

    def test_a_failed_second_call_keeps_the_first_plan(self):
        m, planner, said = self.run_plan(plan(BASH), RuntimeError("The read operation timed out"))
        self.assertEqual(m["tasks"][0]["test"], BASH)
        self.assertIn("den første plan bruges", said)


class LinuxTests(unittest.TestCase):
    def test_only_tasks_with_linux_pieces_are_listed(self):
        self.assertEqual(o.linux_tests(plan(PS, BASH, "cd t; python x.py; echo $?")["tasks"]),
                         {"M1.T2": ["test -f", "grep"], "M1.T3": ["echo $?"]})


if __name__ == "__main__":
    unittest.main()
