"""The small characters in the bottom bar: one for each subagent that works now."""
import json, re, shutil, subprocess, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import check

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

    def test_each_keeps_its_character(self):
        got = self.js("""(() => { const a = {title: "", what: "think", tool: ""}, out = [];
            const s = (names, t) => out.push(Object.fromEntries(Object.entries(crewStep(Object.fromEntries(names.map(n => [n, a])), t))
                .map(([n, x]) => [n, [x.slot, !!x.done]])));
            s(["a", "b", "c"], 1000); s(["b", "c"], 2000); s(["b", "c", "d"], 3000); s(["d"], 4000); s(["d"], 4000 + CREW_DONE_MS);
            return out; })()""")
        self.assertEqual(got[0], {"a": [0, False], "b": [1, False], "c": [2, False]})
        self.assertEqual(got[1]["a"], [0, True])                                   # says that it is done for a moment
        self.assertEqual(got[2], {"b": [1, False], "c": [2, False], "d": [0, False]})   # a new one needs the place
        self.assertEqual(got[3], {"b": [1, True], "c": [2, True], "d": [0, False]})
        self.assertEqual(got[4], {"d": [0, False]})


if __name__ == "__main__":
    unittest.main()
