"""A wish with no room in a milestone comes along next time by itself; one that cannot be done is put off, and the user is told."""
import sys, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import orchestrator as o
import webview

LATER = {"planned": False, "later": True, "reason": "M er fuld"}
NEVER = {"planned": False, "later": False, "reason": "kræver en printer"}
PLANNED = {"planned": True, "later": False, "reason": ""}


class WishPostponed(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.st = o.State(tmp.name)
        self.st.data = {"goal": "En app", "milestones": []}
        self.dir = Path(tmp.name) / ".orch"
        self.dir.mkdir(exist_ok=True)
        for target, name, new in ((o, "WISHES_FILE", self.dir / "WISHES.json"), (o, "say", mock.Mock()),
                                  (o, "notify", mock.Mock()), (webview, "_exclude", mock.Mock())):
            p = mock.patch.object(target, name, new)
            setattr(self, name, p.start())
            self.addCleanup(p.stop)
        o.wishes_save([{"id": "a", "text": "Udskriv loggen", "at": 1, "status": "waiting"}])

    def milestone(self, answer):
        """The planner proposes a milestone with this answer for the wish, and the user approves it."""
        m = {"title": "M", "status": "approved"}
        self.st.data["milestones"].append(m)
        o.wishes_proposed(m, [{"id": "a", **answer}])
        o.wishes_approved(self.st, m)
        return o.wishes_load()[0]

    def pushes(self):
        return [c[0][0] for c in self.notify.call_args_list]

    def test_no_room_waits_and_is_planned_next_time(self):
        x = self.milestone(LATER)
        self.assertEqual((x["status"], x["note"]), ("waiting", "ikke plads i M1: M er fuld"))
        self.assertIn("- id a (postponed 1 of at most 2 times): Udskriv loggen", o.wishes_context())
        self.assertEqual(self.pushes(), [])
        x = self.milestone(PLANNED)
        self.assertEqual((x["status"], x["milestone"], x["note"]), ("planned", "M2", ""))
        self.assertNotIn("postponed", x)

    def test_the_goal_is_not_complete_while_it_waits(self):
        def plan():
            answer = {"goal_complete": True, "title": "M2", "rationale": "", "tasks": [], "wishes": []}
            with mock.patch.object(o, "project_context", return_value=""), mock.patch.object(o, "pcall", return_value=answer):
                return o.plan_milestone(self.st, SimpleNamespace(name="x"))
        self.milestone(LATER)
        self.assertIsNotNone(plan())
        self.milestone(NEVER)
        self.assertIsNone(plan())

    def test_what_cannot_be_done_is_put_off_with_a_push(self):
        x = self.milestone(NEVER)
        self.assertEqual((x["status"], x["note"]), ("deferred", "kræver en printer"))
        self.assertEqual(o.wishes_context(), "")
        self.assertEqual(len(self.pushes()), 1)
        self.assertIn("kræver en printer", self.pushes()[0])

    def test_an_answer_without_later_is_put_off_as_before(self):
        self.assertEqual(self.milestone({"planned": False, "reason": "nej"})["status"], "deferred")

    def test_no_room_three_times_in_a_row_is_put_off(self):
        self.assertEqual([self.milestone(LATER)["status"] for _ in range(3)], ["waiting", "waiting", "deferred"])
        self.assertEqual(o.wishes_load()[0]["note"], "ikke plads 3 gange i træk: M er fuld")
        self.assertEqual(len(self.pushes()), 1)

    def test_try_again_and_edit_start_the_count_over(self):
        for body in ({"action": "retry"}, {"action": "edit", "text": "Udskriv alt"}):
            self.milestone(LATER)
            self.assertIsNone(webview.wish_edit(self.dir, {"id": "a", **body}))
            x = o.wishes_load()[0]
            self.assertEqual((x["status"], x["note"]), ("waiting", ""))
            self.assertNotIn("postponed", x)

    def test_plan_tab_tells_the_two_apart(self):
        self.milestone(LATER)
        self.milestone(NEVER)
        self.st.save()
        got = [webview.milestone_detail(self.dir, n)["wishes"][0] for n in (1, 2)]
        self.assertEqual([(w["planned"], w["later"]) for w in got], [(False, True), (False, False)])

    def test_the_planner_must_answer_later(self):
        self.assertIn("later", o.PLAN_SCHEMA["properties"]["wishes"]["items"]["required"])


if __name__ == "__main__":
    unittest.main()
