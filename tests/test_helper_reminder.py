"""The worker is reminded once to use a subagent when it has read many files itself."""

import io, json, sys, unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import orchestrator as o

STEP = {"type": "status", "phase": "step_end"}


def read(p, key="path"):
    return {"type": "tool_call", "tool": "read", "input": {key: p}}


class Reminder(unittest.TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir, self.said, self.final = Path(d.name), [], {"helper_may": True}
        for k, v in (("LOOP_FINAL", self.final), ("LOOP_STATE", SimpleNamespace(proj=self.dir)), ("TIP_CODE", "abc123"),
                     ("CURRENT_TASK", {"id": "M1.T1"}), ("tips_for", lambda i: []), ("say", lambda *a: self.said.append(a[0]))):
            p = mock.patch.object(o, k, v)
            p.start()
            self.addCleanup(p.stop)

    def run_events(self, *evs):
        o.follow_events(io.StringIO("".join(json.dumps(e) + "\n" for e in evs)), self.dir / "e.jsonl", self.final)

    def reminders(self):
        return [s for s in self.said if "mindet om" in s]

    def test_comes_at_the_limit_and_goes_away(self):
        self.run_events(*[read(f"a{i}.py") for i in range(o.SUBAGENT_FILES - 1)])
        self.assertIsNone(o.live_tip())
        self.run_events(read("last.py"))
        self.assertIn("PÅMINDELSE FRA ORCHESTRATOREN abc123", o.live_tip())
        self.assertIn(f"læst {o.SUBAGENT_FILES} forskellige", o.live_tip())
        self.run_events(*[STEP] * (o.HELPER_TIP_STEPS - 1))
        self.assertIsNotNone(o.live_tip())
        self.run_events(STEP)
        self.assertIsNone(o.live_tip())

    def test_only_once(self):
        self.run_events(*[read(f"a{i}.py") for i in range(40)], *[STEP] * 5, *[read(f"b{i}.py") for i in range(40)])
        self.assertIsNone(o.live_tip())
        self.assertEqual(len(self.reminders()), 1)

    def test_the_same_file_counts_once(self):
        self.run_events(*[read(p, k) for p in ("x/a.py", "x\\a.py" if o.os.name == "nt" else "x/a.py", str(self.dir / "x" / "a.py"),
                                               "x/../x/a.py") for k in ("path", "file_path", "path")])
        self.assertEqual(len(self.final["read_files"]), 1)
        self.assertEqual(self.reminders(), [])

    def test_not_after_a_helper(self):
        call = {"type": "tool_call", "tool": "subagent", "input": {"description": "Find", "prompt": "Find x"}}
        self.run_events(call, *[read(f"a{i}.py") for i in range(20)])
        self.assertIsNone(o.live_tip())

    def test_a_helper_ends_the_reminder(self):
        call = {"type": "tool_call", "tool": "subagent", "input": {"description": "Find", "prompt": "Find x"}}
        self.run_events(*[read(f"a{i}.py") for i in range(8)])
        self.assertIsNotNone(o.live_tip())
        self.run_events(call)
        self.assertIsNone(o.live_tip())

    def test_not_without_the_rule_in_the_prompt(self):   # a model test, Hermes or Claude as worker
        self.final["helper_may"] = False
        self.run_events(*[read(f"a{i}.py") for i in range(20)])
        self.assertIsNone(o.live_tip())

    def test_odd_arguments(self):
        self.run_events({"type": "tool_call", "tool": "read", "input": "x"}, {"type": "tool_call", "tool": "read"}, read(None), read(5))
        self.assertIsNone(o.live_tip())

    def test_together_with_the_guards_tip(self):
        self.final.update(guard_tip="Du går i ring", helper_tip="[PÅMINDELSE]")
        self.assertIn("Du går i ring", o.live_tip())
        self.assertIn("[PÅMINDELSE]", o.live_tip())


if __name__ == "__main__":
    unittest.main()
