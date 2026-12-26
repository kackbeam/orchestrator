"""The small characters: one for each subagent, in the bottom bar while it works and on its rows in the log."""
import json, re, shutil, subprocess, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import check, crew

NODE = shutil.which("node")
TASK = "[03:24:12] ▶ M1.T1 Noget (forsøg 1)"


def sub(n, rest):
    return f"[03:56:04]     🧩 subagent agent-{n} {rest}"


@unittest.skipUnless(NODE, "node is not installed")
class Crew(unittest.TestCase):
    def js(self, expression):
        page = check.page_script((ROOT / "webview.py").read_text(encoding="utf-8"))
        code = re.search(r"^const CREW = .*?(?=^function crewDraw)", page, re.S | re.M)[0]
        r = subprocess.run([NODE, "-"], input=f"{code}\nconsole.log(JSON.stringify({expression}));", capture_output=True, text=True,
                           encoding="utf-8", timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def read(self, *lines):
        return self.js(f"crewRead({json.dumps([TASK, *lines])})")

    def test_drawings_are_whole(self):
        for c in self.js("CREW"):
            with self.subTest(name=c["name"]):
                if "emoji" in c:                                 # J-Rod is one character, not pixels
                    self.assertEqual((c["name"], c["emoji"]), ("J-Rod", "👽"))
                    continue
                self.assertEqual([len(r) for r in c["px"]], [12] * 13)
                self.assertEqual(set("".join(c["px"])) - {"."}, set(c["pal"]))
        whats = self.js("[...CREW_DO.map(d => d[1]), 'think', 'other', 'done']")
        self.assertEqual(self.js(f"CREW.every(c => {json.dumps(whats)}.every(w => c.say[w]))"), True)

    def test_what_it_does(self):
        on = self.read(sub(1, "startet: Find kald"), sub(2, "startet: Læs log"), sub(2, "▸ grep: foo: bar"))
        self.assertEqual((on["agent-1"]["title"], on["agent-1"]["what"]), ("Find kald", "think"))
        self.assertEqual((on["agent-2"]["what"], on["agent-2"]["tool"]), ("find", "grep: foo: bar"))

    def test_gone_when_done_and_back_when_it_goes_on(self):
        lines = [sub(1, "startet: A"), sub(1, "færdig (1:05 min, 4 modelkald, 5 værktøjskald, 3 tokens): Done")]
        self.assertEqual(self.read(*lines), {})
        self.assertIn("agent-1", self.read(*lines, sub(1, "fortsætter")))

    def test_the_end_of_the_attempt_ends_them(self):
        for end in ("[04:00:00]     worker brugte 20 trin, største kontekst 94k", "[04:00:00] ▶ M1.T2 Nyt",
                    "[04:00:00] ✔ M1.T1 bestået og committet", "[04:00:00]   worker stoppet efter 30 min (timeout)",
                    "===== 2026-12-24 02:24:16 orchestrator startet"):
            with self.subTest(end=end):
                self.assertEqual(self.read(sub(1, "startet: A"), end), {})

    def test_a_scout_that_was_stopped_is_gone(self):
        """It never says "færdig". Boo stood as "På arbejde nu: ukendt opgave" for an hour after it was stopped."""
        scout = ["[20:06:36]     🧩 subagent spejder/Boo startet: finder stederne", "[20:11:45]     🧩 subagent spejder/Boo ▸ grep: receiver"]
        self.assertIn("spejder/Boo", self.read(*scout))
        for end in ("🧩 ingen oversigt (361 s, 105k tokens læst): ikke færdig efter 6 min. Workeren går i gang uden",
                    "🧩 spejderen fejlede (fejl). Workeren går i gang uden",
                    "🧩 spejderens oversigt er med i workerens prompt (54 s, 304k tokens læst, 33 linjer)"):
            with self.subTest(end=end):
                lines = [*scout, "[20:12:34]     " + end, "[20:12:35]     🧩 subagent spejder: modelkaldet blev afbrudt"]
                self.assertEqual(self.read(*lines), {})
                self.assertEqual(self.js(f"({json.dumps([TASK, *lines])}.forEach(crewNote), crewBusy)"), {})
                self.assertEqual(list(self.read(*lines, "[20:19:45]     🧩 subagent testmap/J-Rod startet: Kortlæg")), ["testmap/J-Rod"])

    def test_the_run_still_says_it_so(self):
        """The page knows the end of the scout by these words in the log."""
        source = (ROOT / "orchestrator.py").read_text(encoding="utf-8")
        for words in ("🧩 ingen oversigt (", "🧩 spejderen fejlede (", "🧩 spejderens oversigt er med i "):
            self.assertIn(f'say(f"    {words}', source)

    def who(self, *lines):
        """The character each name has after every line."""
        return self.js(f"{json.dumps([TASK, *lines])}.map(l => (crewNote(l), {{...crewWho}})).slice(1)")

    def test_each_keeps_its_character(self):
        done = "færdig (1:05 min, 4 modelkald, 5 værktøjskald, 3 tokens): Done"
        got = self.who(sub(1, "startet: A"), sub(2, "startet: B"), sub(1, "▸ read: a.py"), sub(1, done), sub(3, "startet: C"),
                       sub(2, "▸ grep: x"), sub(1, "fortsætter"), sub(3, done), sub(2, done), sub(2, "fortsætter"))
        self.assertEqual([got[i] for i in (0, 1, 2, 3)], [{"agent-1": 0}] + [{"agent-1": 0, "agent-2": 1}] * 3)
        self.assertEqual(got[5], {"agent-1": 0, "agent-2": 1, "agent-3": 0})    # the first free one, also just after it got done
        self.assertEqual(got[6]["agent-1"], 2)                                  # its own is taken now
        self.assertEqual(got[9]["agent-2"], 1)                                  # goes on as the same, though 0 is free

    def test_every_row_says_which_agent(self):
        """The Log said only "spejder" on each row, and that looked like a kind of tool call."""
        page = check.page_script((ROOT / "webview.py").read_text(encoding="utf-8"))
        code = re.search(r"^function esc\([^\n]*", page, re.M)[0] + "\n" + re.search(r"^function whoTag\(.*?^}", page, re.S | re.M)[0]
        text = lambda who, tag, crew: re.sub(r"<[^>]*>", "|", self.js(f"(() => {{ {code}\nreturn whoTag({{who: {json.dumps(who)}, tag: {json.dumps(tag)}}}, {crew}); }})()"))
        self.assertEqual(text("spejder/Boo", "read", "CREW[2]"), "|Boo|")
        self.assertEqual(text("spejder/Boo", "", "CREW[2]"), "|Boo||agent · spejder|")
        self.assertEqual(text("doc-checker", "read", "null"), "|doc-checker|")      # more agents than characters
        self.assertEqual(text("doc-checker", "", "null"), "|agent · doc-checker|")

    def top(self, agent, phase, *lines, was=""):
        """What the top of the page says, after these log lines."""
        page = check.page_script((ROOT / "webview.py").read_text(encoding="utf-8"))
        code = re.search(r"^const LPH = .*?(?=^function lnow)", page, re.S | re.M)[0]
        return self.js(f"""(() => {{ let lagent = {json.dumps(agent)}, lagentWas = {json.dumps(was or agent)}; {code}
            {json.dumps([TASK, *lines])}.forEach(crewNote); return phaseText({json.dumps(phase)}); }})()""")

    def test_the_top_uses_the_same_name_as_the_log(self):
        """The top said "Subagent spejder" while the log said BitCruncher: the live file knows only the job."""
        start = "[01:10:40]     🧩 subagent spejder/BitCruncher startet: finder stederne"
        done = "[01:11:40]     🧩 subagent spejder/BitCruncher færdig (1:00 min, 4 modelkald, 5 værktøjskald, 3 tokens): x"
        self.assertEqual(self.top("spejder", "prompt", start), "📥 BitCruncher læser prompten")
        self.assertEqual(self.top("spejder", "think", start), "💭 BitCruncher tænker")
        self.assertEqual(self.top("", "wait", start, was="spejder"), "⚙️ BitCruncher kører værktøj")     # between two of its calls
        self.assertEqual(self.top("", "wait", start, done, was="spejder"), "⚙️ kører værktøj")          # it is done: the worker's own tool
        self.assertEqual(self.top("", "think", start), "💭 tænker")                                      # the worker's own call

    def test_the_top_never_takes_the_name_from_an_earlier_task(self):
        old = "[01:00:00]     🧩 subagent spejder/Boo startet: finder stederne"
        self.assertEqual(self.top("spejder", "think", old, TASK), "💭 subagent spejder tænker")          # the log has not told yet
        self.assertEqual(self.top("spejder", "think", old, TASK, old.replace("Boo", "J-Rod")), "💭 J-Rod tænker")

    def test_the_run_says_who_it_is(self):
        """The name in the log decides, also when the page has not seen the line where the subagent started."""
        got = self.who(sub("1/Boo", "▸ read: a.py"), sub("2/J-Rod", "startet: B"), sub("1/Boo", "færdig (0:05 min): x"))
        self.assertEqual(got[-1], {"agent-1/Boo": 2, "agent-2/J-Rod": 1})
        self.assertEqual(self.js("['agent-1/J-Rod', 'agent-1', 'a/b'].map(crewIs)"),
                         [{"n": "agent-1", "k": 1}, {"n": "agent-1", "k": None}, {"n": "a/b", "k": None}])

    def jobs(self, on=None, **now):
        """Which of the three are at work, and what each does: {place: [title, what]}."""
        now = {"run": True, "task": {"id": "M1.T1", "title": "Søgning", "started": 1}, "phase": "think", "tool": "", **now}
        return self.js(f"Object.fromEntries(Object.values(crewJobs({json.dumps(on or {})}, {json.dumps(now)})).map(a => [a.slot, [a.title, a.what]]))")

    def test_each_has_a_job_of_its_own(self):
        self.assertEqual(self.jobs(), {"0": ["M1.T1 Søgning", "think"]})
        self.assertEqual(self.jobs(phase="wait", tool="read: a.py"), {"0": ["M1.T1 Søgning", "read"]})
        self.assertEqual(self.jobs(test="Kører opgavens test"), {"1": ["Kører opgavens test", "run"]})
        self.assertEqual(self.jobs(busy={"kind": "review", "text": "review (M1.T1 test)"}), {"1": ["Review: M1.T1 test", "find"]})
        self.assertEqual(self.jobs(task=None, busy={"kind": "plan", "text": "planlægning af næste milepæl"}), {"2": ["planlægning af næste milepæl", "think"]})
        self.assertEqual(self.jobs(task=None, busy={"kind": "tip", "text": "dokumentation af milepælen"}), {"2": ["dokumentation af milepælen", "write"]})

    def test_the_worker_goes_on_while_the_planner_writes_a_tip(self):
        self.assertEqual(set(self.jobs(busy={"kind": "tip", "text": "tip"})), {"0", "2"})
        self.assertEqual(set(self.jobs(busy={"kind": "tip", "text": "find årsagen"})), {"0", "1"})

    def test_nobody_works_when_the_run_waits_or_has_stopped(self):
        self.assertEqual((self.jobs(run=False), self.jobs(ask="Godkend milepælen?")), ({}, {}))

    def test_a_subagent_keeps_its_character(self):
        on = {"agent-1/BitCruncher": {"slot": 0, "title": "Find kald", "what": "find", "tool": ""}}
        self.assertEqual(self.jobs(on), {"0": ["Find kald", "find"]})

    def test_same_names_as_the_run(self):
        self.assertEqual(self.js("CREW.map(c => c.name)"), list(crew.NAMES))

    def test_the_hat_grows_with_the_level(self):
        hats = self.js("[1, 2, 10, 50].map(crewHat)")
        self.assertEqual(hats, sorted(hats))
        self.assertLess(hats[0], hats[1])
        self.assertEqual(self.js("[0, 3].map(h => crewSvg(CREW[1], h).includes('polygon'))"), [False, True])

    def test_a_new_attempt_starts_over(self):
        got = self.who(sub(1, "startet: A"), "[04:00:00]     worker brugte 20 trin, største kontekst 94k", sub(2, "startet: B"))
        self.assertEqual(got[-1]["agent-2"], 0)

    def test_a_fourth_has_no_character(self):
        got = self.who(*(sub(i, "startet: A") for i in (1, 2, 3, 4)))
        self.assertEqual(got[-1], {"agent-1": 0, "agent-2": 1, "agent-3": 2})

    def test_the_bar(self):
        got = self.js("""(() => { const out = [], a = s => ({title: "", what: "think", tool: "", slot: s});
            const s = (on, t) => out.push(Object.fromEntries(Object.entries(crewStep(on, t)).map(([n, x]) => [n, [x.slot, !!x.done]])));
            s({a: a(0), b: a(1)}, 1000); s({b: a(1)}, 2000); s({b: a(1), d: a(0)}, 3000); s({d: a(0)}, 4000); s({d: a(0)}, 4000 + CREW_DONE_MS);
            s({d: a(0), e: a(undefined)}, 20000); return out; })()""")
        self.assertEqual(got, [{"a": [0, False], "b": [1, False]}, {"a": [0, True], "b": [1, False]},   # says that it is done for a moment
                               {"b": [1, False], "d": [0, False]},                                      # a new one has its character
                               {"b": [1, True], "d": [0, False]}, {"d": [0, False]}, {"d": [0, False]}])


if __name__ == "__main__":
    unittest.main()
