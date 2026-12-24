"""The user's messages to the worker outrank the task, and the user is told when the worker does not follow one."""
import json, sys, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import orchestrator as o
import webview

TASK = {"id": "M1.T1", "title": "t", "prompt": "p", "files": ["a.py"], "done_when": "d", "test": "x", "base": "abc", "attempts": 1}


class Messages(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.orch = self.root / ".orch"
        (self.orch / "logs").mkdir(parents=True)
        self.said, self.pushed = [], []
        for name, val in (("TIPS_FILE", self.orch / "TIPS.json"), ("CURRENT_TASK", dict(TASK)), ("ATTEMPT_TIPS", set()), ("TIP_SHOWN", {}),
                          ("LOOP_FINAL", None), ("TIP_CODE", "abc123"), ("say", lambda *a: self.said.append(a[0])),
                          ("notify", lambda m, *a, **k: self.pushed.append(m))):
            p = mock.patch.object(o, name, val)
            p.start()
            self.addCleanup(p.stop)

    def tips(self, *texts, **more):
        lst = [{"id": f"t{i}", "text": t, "at": i, "task": "M1.T1", "seen": None, **more} for i, t in enumerate(texts, 1)]
        o.tips_save(o.tips_load() + lst)

    def prompt(self, worker="claude", **task):
        """The prompt of one attempt, caught where it is handed to the worker."""
        st = SimpleNamespace(proj=self.root, dir=self.orch, logs=self.orch / "logs", data={"goal": "g"}, save=lambda: None)
        seen = []
        stop = mock.Mock(side_effect=lambda st, t, prompt, log: seen.append(prompt) or "")
        with mock.patch.object(o, "WORKER", worker), mock.patch.object(o, "run_claude_worker", stop), mock.patch.object(o, "git", return_value=""), \
                mock.patch.object(o, "worker_lessons_block", return_value=""):
            o.run_worker(st, {**TASK, **task})
        return seen[0]

    def test_a_message_while_it_works_outranks_the_task(self):
        self.tips("Drop opgaven")
        t = o.live_tip()
        self.assertIn("[BESKED FRA BRUGEREN abc123", t)
        self.assertIn("går forud for opgaven", t)
        self.assertIn("1. Drop opgaven", t)
        self.assertNotIn("strider mod opgaven", t)

    def test_after_a_few_calls_only_the_message_itself(self):
        self.tips("Drop opgaven")
        first = [o.live_tip() for _ in range(o.TIP_FULL_CALLS)]
        self.assertTrue(all("går forud for opgaven" in t for t in first))
        later = o.live_tip()
        self.assertIn("[BESKED FRA BRUGEREN abc123", later)
        self.assertIn("1. Drop opgaven", later)      # the model has no other copy of it
        self.assertIn("nævn den ikke", later)
        self.assertNotIn("går forud for opgaven", later)
        self.assertLess(len(later), len(first[0]) / 2)

    def test_a_new_message_is_sent_in_full(self):
        self.tips("Et")
        for _ in range(o.TIP_FULL_CALLS + 2):
            o.live_tip()
        lst = o.tips_load() + [{"id": "ny", "text": "To", "at": 9, "task": "M1.T1", "seen": None}]
        o.tips_save(lst)
        t = o.live_tip()
        self.assertIn("går forud for opgaven", t)
        self.assertIn("1. Et\n2. To", t)

    def test_a_new_attempt_starts_over(self):
        o.TIP_SHOWN["t1"] = 9
        self.prompt()
        self.assertEqual(o.TIP_SHOWN, {})

    def test_the_planners_own_tip_does_not(self):
        self.tips("Brug en cache", by="planner")
        t = o.live_tip()
        self.assertIn("TIP FRA PLANLÆGGEREN", t)
        self.assertIn("ikke strider mod opgaven", t)
        self.assertNotIn("BESKED FRA BRUGEREN", t)

    def test_in_the_prompt_too(self):
        self.tips("Drop opgaven", "Lav kun menuen")
        text = self.prompt()
        self.assertIn("går forud for opgaven", text)
        self.assertIn("1. Drop opgaven\n2. Lav kun menuen", text)

    def test_a_message_from_before_the_start_is_repeated_too(self):
        """"use sub_agent for help", written just before M18.T5, stood only in the prompt, and the worker did nothing with it."""
        self.tips("Brug subagenter")
        self.tips("Brug en cache", by="planner", id="p1")
        self.prompt()
        for _ in range(o.TIP_FULL_CALLS + 1):
            t = o.live_tip()
            self.assertIn("1. Brug subagenter", t)
            self.assertIn("ingen ny besked", t)              # the prompt has it with the whole order
            self.assertIn("gå videre med opgaven", t)        # one worker sent out 46 helpers for one message
            self.assertNotIn("går forud for opgaven", t)
            self.assertNotIn("Brug en cache", t)             # advice: once is enough
        self.assertTrue(all(x["seen"] for x in o.tips_load()))

    def test_the_number_is_the_same_later(self):
        self.tips("Et", "To")
        o.ATTEMPT_TIPS.add("t1")        # already in the prompt
        self.assertIn("2. To", o.live_tip())
        self.assertNotIn("1. Et", o.live_tip())

    def test_the_user_is_told_once_when_it_is_not_followed(self):
        self.tips("Drop opgaven", "Brug blå")
        events = [json.dumps({"type": "text", "text": "**BESKED 1 IKKE FULGT:** testen kræver filen\nJeg går videre"}) + "\n"] * 2
        o.follow_events(iter(events), self.orch / "e.jsonl", {})
        self.assertEqual(len(self.pushed), 1)
        self.assertIn("Drop opgaven", self.pushed[0])
        self.assertIn("testen kræver filen", self.pushed[0])
        self.assertEqual([t.get("refused") for t in o.tips_load()], ["testen kræver filen", None])
        with mock.patch.object(webview, "read_plan", return_value={}):
            self.assertEqual(webview.tips_state(self.orch)[0]["refused"], "testen kræver filen")

    def test_without_a_known_number_it_is_the_newest(self):
        for name in ("", "abc123 ", "7 "):      # a real model used the code as the number
            with self.subTest(name=name):
                o.tips_save([])
                self.tips("Et", "To")
                o.tips_refused("M1.T1", f"BESKED {name}IKKE FULGT: kan ikke")
                self.assertEqual([t.get("refused") for t in o.tips_load()], [None, "kan ikke"])

    def test_other_text_marks_nothing(self):
        self.tips("Et")
        for text in ("Beskeden er fulgt", "BESKED 1 IKKE FULGT: <grund>", "BESKED 1 FULGT: ja", "BESKED 1 IKKE FULGT:", "", None):
            o.tips_refused("M1.T1", text)
        self.assertEqual((o.tips_load()[0].get("refused"), self.pushed), (None, []))

    def test_a_new_attempt_may_follow_it_and_does_not_push_again(self):
        self.tips("Drop opgaven")
        o.tips_refused("M1.T1", "BESKED 1 IKKE FULGT: nej")
        self.prompt()
        self.assertNotIn("refused", o.tips_load()[0])
        o.tips_refused("M1.T1", "BESKED 1 IKKE FULGT: stadig nej")
        self.assertEqual((o.tips_load()[0]["refused"], len(self.pushed)), ("stadig nej", 1))


if __name__ == "__main__":
    unittest.main()
