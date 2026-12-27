"""A plan without "wishes" is used when no wish waits, and refused when one does."""
import json, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import orchestrator as o

PLAN = {"goal_complete": False, "title": "M1", "rationale": "r", "tasks": []}


class PlanWithoutWishes(unittest.TestCase):
    def ask(self, wishes, *answers):
        """(the plan, how many times the planner was asked)"""
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "WISHES.json"
            f.write_text(json.dumps(wishes), encoding="utf-8")
            p = o.DeepSeekPlanner.__new__(o.DeepSeekPlanner)
            p.model = "deepseek-flash"
            replies = [{"choices": [{"message": {"content": json.dumps(a)}}], "usage": {}} for a in answers]
            with mock.patch.object(o, "WISHES_FILE", f), mock.patch.object(o.DeepSeekPlanner, "_chat", side_effect=replies) as chat, \
                    mock.patch.object(o, "spend"), mock.patch.object(o, "ledger"), mock.patch.object(o, "say"):
                return p.call("s", "u", o.plan_schema()), chat.call_count

    def test_used_when_no_wish_waits(self):
        for wishes in ([], [{"id": "a", "status": "done"}, {"id": "b", "status": "deferred"}]):
            self.assertEqual(self.ask(wishes, PLAN), (PLAN, 1))

    def test_asked_again_when_a_wish_waits(self):
        full = {**PLAN, "wishes": [{"id": "a", "planned": True, "later": False, "reason": ""}]}
        self.assertEqual(self.ask([{"id": "a", "status": "waiting"}], PLAN, full), (full, 2))

    def test_other_missing_fields_are_still_refused(self):
        self.assertEqual(self.ask([], {"title": "M1"}, PLAN), (PLAN, 2))
        self.assertIn("wishes", o.PLAN_SCHEMA["required"])   # the shared schema is not changed


if __name__ == "__main__":
    unittest.main()
