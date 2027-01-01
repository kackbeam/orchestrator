"""The numbers, levels and badges of the three characters that play the subagents (crew.py)."""
import json, sys, tempfile, threading, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import crew
import orchestrator as o


def done(secs=20, tokens="1.200", answer="Fundet i a.py"):
    return f"færdig ({secs // 60}:{secs % 60:02d} min, 4 modelkald, 5 værktøjskald, {tokens} tokens): {answer}"


class Numbers(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "crew.json"
        self.c = crew.Crew(self.file, "Demo")
        luck = mock.patch.object(crew.random, "choice", lambda free: free[0])   # the first free one, so that a test knows who it is
        luck.start()
        self.addCleanup(luck.stop)

    def say(self, name, text):
        return self.c.note(f"subagent {name} {text}")

    def saved(self, who):
        return crew.load(self.file)[who]

    def test_a_mission(self):
        self.assertEqual(self.say("agent-1", "startet: Find X"), "subagent agent-1/BitCruncher startet: Find X")
        self.assertEqual(self.say("agent-1", "▸ read: a.py"), "subagent agent-1/BitCruncher ▸ read: a.py")
        self.say("agent-1", "▸ grep: X")
        self.assertEqual(self.say("agent-1", done()), "subagent agent-1/BitCruncher " + done())
        s = self.saved("BitCruncher")
        self.assertEqual([s[k] for k in ("started", "done", "failed", "reads", "searches", "tokens", "fast")], [1, 1, 0, 1, 1, 1200, 20])
        self.assertEqual([s["last"][k] for k in ("title", "project", "secs", "ok")], ["Find X", "Demo", 20, True])

    def test_the_time_of_the_last_call_is_kept(self):
        """The Crew tab shows how long ago each one was sent out, also while it is still at work or if it fails."""
        self.assertIsNone(self.saved("BitCruncher")["called"])
        with mock.patch.object(crew.time, "time", return_value=1_800_000_000):
            self.say("agent-1", "startet: Find X")
        self.assertEqual(self.saved("BitCruncher")["called"], 1_800_000_000)
        self.assertIsNone(self.saved("J-Rod")["called"])

    def test_each_has_its_own_number(self):
        for who in ("Boo", "J-Rod", "Boo", "Boo"):
            with mock.patch.object(crew.random, "choice", lambda free: who):
                self.say("spejder", "startet: x")
            self.say("spejder", done())
            self.c.over()
        for key in ("started", "done"):
            self.assertEqual([self.saved(n)[key] for n in crew.NAMES], [0, 1, 3])

    def test_the_draw_is_among_all_the_free_ones(self):
        seen = []
        with mock.patch.object(crew.random, "choice", lambda free: seen.append(list(free)) or free[-1]):
            self.say("agent-1", "startet: x")
            self.say("agent-2", "startet: x")
            self.say("agent-1", done())
            self.say("agent-3", "startet: x")
        self.assertEqual(seen, [["BitCruncher", "J-Rod", "Boo"], ["BitCruncher", "J-Rod"], ["BitCruncher", "Boo"]])

    def test_numbers_go_on_in_the_next_run(self):
        self.say("agent-1", "startet: x")
        self.assertIn("/BitCruncher ", crew.Crew(self.file).note("subagent agent-1 startet: y"))
        self.assertEqual(self.saved("BitCruncher")["started"], 2)

    def test_no_answer_and_never_back_are_failures(self):
        self.say("agent-1", "startet: x")
        self.say("agent-1", done(answer="intet svar"))
        with mock.patch.object(crew.random, "choice", lambda free: "J-Rod"):
            self.say("agent-2", "startet: y")
        self.c.over()
        self.c.over()
        self.assertEqual([(self.saved(n)["done"], self.saved(n)["failed"]) for n in crew.NAMES], [(0, 1), (0, 1), (0, 0)])
        self.assertIsNone(self.saved("BitCruncher")["fast"])
        self.assertFalse(self.saved("J-Rod")["last"]["ok"])

    def test_one_that_goes_on_is_the_same_mission(self):
        self.say("agent-1", "startet: x")
        self.say("agent-1", done(tokens="1.000"))
        self.assertEqual(self.say("agent-1", "fortsætter"), "subagent agent-1/BitCruncher fortsætter")
        self.say("agent-1", done(300, "1.500"))       # the proxy counts on from the first time
        self.say("agent-1", "fortsætter")
        self.c.over()
        s = self.saved("BitCruncher")
        self.assertEqual([s[k] for k in ("started", "done", "failed", "tokens", "fast")], [1, 1, 0, 1500, 20])

    def test_three_at_once_and_a_fourth(self):
        got = [self.say(f"agent-{i}", "startet: x") for i in (1, 2, 3, 4)]
        self.assertEqual([g.split()[1] for g in got], ["agent-1/BitCruncher", "agent-2/J-Rod", "agent-3/Boo", "agent-4"])
        self.assertEqual(self.say("agent-4", "▸ read: a"), "subagent agent-4 ▸ read: a")
        self.assertEqual([self.saved(n)["trio"] for n in crew.NAMES], [1, 1, 1])

    def test_caught(self):
        self.say("agent-1", "startet: x")
        self.assertEqual(self.c.caught("agent-1"), "agent-1/BitCruncher")
        self.assertEqual(self.c.caught("(ukendt)"), "(ukendt)")
        self.assertEqual(self.saved("BitCruncher")["caught"], 1)

    def test_three_threads(self):
        def work(i):
            for _ in range(10):
                self.say(f"agent-{i}", "startet: x")
                self.say(f"agent-{i}", done())
        ts = [threading.Thread(target=work, args=(i,)) for i in range(3)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(sum(self.saved(n)["done"] for n in crew.NAMES), 30)

    def test_the_file_never_disturbs_the_run(self):
        for bad in ("not json", "[]", '{"crew": {"Boo": 3}}'):
            self.file.write_text(bad, encoding="utf-8")
            self.assertEqual(crew.load(self.file)["Boo"], crew.EMPTY)
        self.say("agent-1", "startet: x")
        before = self.file.read_text(encoding="utf-8")
        with mock.patch.object(crew.Path, "read_text", side_effect=PermissionError):     # locked now: nothing is overwritten
            self.assertEqual(self.say("agent-1", done()), "subagent agent-1/BitCruncher " + done())
        self.assertEqual(self.file.read_text(encoding="utf-8"), before)

    def test_no_file_saves_nothing(self):
        with mock.patch.object(crew, "save") as save:
            c = crew.Crew()
            got = []
            for i in range(3):
                got.append(c.note("subagent a startet: x").split()[1])
                c.over()
        self.assertEqual(got, ["a/BitCruncher"] * 3)
        self.assertEqual(c.stats["BitCruncher"]["started"], 3)      # still counted while it runs
        save.assert_not_called()
        self.assertIsNone(o.CREW.file)       # so the tests never touch the real numbers

    def test_levels(self):
        self.assertEqual([crew.need(n) for n in range(1, 6)], [0, 3, 17, 47, 96])
        self.assertEqual([crew.level_of(n) for n in (0, 2, 3, 16, 17, 729)], [1, 1, 2, 2, 3, 10])

    def test_profiles(self):
        stats = crew.load(self.file)
        stats["J-Rod"].update(done=51, fast=15, night=1)
        crew.save(self.file, stats)
        got = {p["name"]: p for p in crew.info(self.file)}
        self.assertEqual(list(got), list(crew.NAMES))
        self.assertEqual({b["name"] for b in got["J-Rod"]["badges"] if b["got"]}, {"Første tur", "Natugle", "Lynet", "Area 51"})
        self.assertEqual([b for b in got["Boo"]["badges"] if b["got"]], [])
        self.assertEqual((got["J-Rod"]["level"], got["J-Rod"]["title"]), (4, "Lys på himlen"))
        for p in crew.PROFILES.values():
            self.assertEqual(len(p["titles"]), len(crew.TITLE_FROM))
        json.dumps(crew.info(self.file))

    def test_the_run_uses_it(self):
        with mock.patch.object(o, "CREW", self.c), mock.patch.object(o, "say") as say:
            o.say_agent("subagent agent-1 startet: Find X")
            o.say_block("Set-Content a.py", "helper", "agent-1")
        self.assertIn("🧩 subagent agent-1/BitCruncher startet: Find X", say.call_args_list[0][0][0])
        self.assertIn("blokeret: subagent agent-1/BitCruncher ville bruge", say.call_args_list[1][0][0])


if __name__ == "__main__":
    unittest.main()
