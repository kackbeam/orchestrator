"""The page's own marks for Ghidra and REA, run in node with the functions taken from the page."""
import json, re, shutil, subprocess, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import check

NODE = shutil.which("node")


@unittest.skipUnless(NODE, "node is not installed")
class ToolMarkTest(unittest.TestCase):
    def js(self, expression, *values):
        page = check.page_script((ROOT / "webview.py").read_text(encoding="utf-8"))
        parts = [re.search(rf"^{start}.*?^{end}", page, re.S | re.M)[0] for start, end in (
            ("const TOOLICON", r"  subagent:[^\n]*"), (r"function toolName\(", ""), ("const WAITS_ON", r"let logWait[^\n]*"), (r"function reTool\(", "}"), (r"function cls\(", "}"), (r"function kind\(", "}"),
            (r"function toolCls\(", "}"), ("const HDOC", r"function hdoing\(.*?^}"),
            (r"function hms\(", ""), (r"function mmss\(", ""), (r"function hlog\(", "}"), (r"function xpTest\(", "}"), (r"function waitsFor\(", "}"))]
        code = "let logLines = [];\n" + "\n".join(parts) + f"\nconsole.log(JSON.stringify({json.dumps(values)}.map(v => {expression})));"
        r = subprocess.run([NODE, "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def log(self, *lines):
        return [tuple(x) for x in self.js("(k => [k.i, k.tag, k.t])(kind(v))", *lines)]

    def test_ghidra(self):
        ctx = "  [kontekst 76k/256k = 30%]"
        self.assertEqual(self.log(
            "▸ pwsh: python tools\\ghidra.py decompile 0x401a20" + ctx, '▸ bash: python -X utf8 "./tools/ghidra.py" strings AES',
            "▸ pwsh: cd x; python tools\\ghidra.py info 0x1 | Select-Object -First 5"),
            [("🐉", "ghidra", "decompile 0x401a20" + ctx), ("🐉", "ghidra", "strings AES"),
             ("🐉", "ghidra", "cd x; python tools\\ghidra.py info 0x1 | Select-Object -First 5")])    # nothing is hidden

    def test_rea(self):
        self.assertEqual([x[:2] for x in self.log("▸ read: work\\rea-overview.txt", "▸ pwsh: Get-Content work\\rea-overview.txt -TotalCount 100",
                                                  "▸ grep: AES   i work/rea-overview.txt")], [("🧬", "rea")] * 3)

    def test_everything_else_is_unchanged(self):
        self.assertEqual([x[1] for x in self.log("▸ read: tools\\ghidra.py", "▸ pwsh: Get-Content tools\\ghidra.py -TotalCount 50",
                                                 "▸ grep: ghidra", "▸ write: findings\\ghidra.md", "▸ pwsh: git status", "▸ read: area.txt")],
                         ["read", "pwsh", "grep", "write", "pwsh", "read"])

    def test_status_and_colour(self):
        self.assertEqual(self.js("hdoing(v[0], v[1])", ["ghidra", "decompile 0x1"], ["pwsh", "python tools\\ghidra.py info 0x1"],
                                 ["rea", "work\\rea-overview.txt"], ["pwsh", "git log"]),
                         ["Slår op i Ghidra", "Slår op i Ghidra", "Læser REA's overblik", "Kigger i git-historikken"])
        self.assertEqual(self.js("toolCls(v)", "ghidra", "rea", "pwsh"), ["t-gh", "t-rea", "t-run"])

    def test_chosen_reviewers_are_not_errors(self):
        """"Fejl-review: DeepSeek" only says who reviews failures; the word made it a red error in the Log."""
        rows = self.js("(k => [k.i, k.c])(kind(v))", "Test-review: Claude (sonnet), på dit abonnement", "Milepæl-review: OpenCode Go (glm-5.3), på Go-abonnementet",
                       "Fejl-review: OpenCode Go (deepseek-v4.1-flash), på Go-abonnementet", "Fejl-review: slået fra",
                       "Karakter til workeren: Claude (haiku), på dit abonnement", "Snydvagt: slået fra")
        self.assertEqual(rows, [["🔎", "k-cloud"]] * 6)
        self.assertEqual(self.js("kind(v).c", "✘ test fejlede:", "gate M3.T2: FEJLEDE", "Fejl i planen"), ["k-err"] * 3)   # real ones stay red

    def test_a_missing_file_is_calm(self):
        self.assertEqual(self.js("(k => [k.i, k.c])(kind(v))", "ℹ filen findes ikke: work\\rea-overview.txt", "ℹ filen findes ikke: src/Error.js"), [["ℹ️", "k-dim"]] * 2)
        self.assertEqual(self.js("kind(v).c", '✘ værktøj fejlede: {"name": "FsError"}'), ["k-err"])

    def test_subagents(self):
        self.assertEqual(self.js("(k => [k.i, k.who || '', k.tag || '', k.t])(kind(v))", "▸ subagent: Find X", "🧩 subagent agent-1 startet: Find X",
                                 "🧩 subagent agent-1 ▸ read: src/a.py", "🧩 subagent kigger færdig (0:12 min): a ▸ b: c", "🧩 subagent agent-1: modelkaldet blev afbrudt"),
                         [["🧩", "", "subagent", "Find X"], ["🧩", "agent-1", "", "startet: Find X"], ["", "agent-1", "read", "src/a.py"],
                          ["🧩", "kigger", "", "færdig (0:12 min): a ▸ b: c"], ["🧩", "agent-1", "", "modelkaldet blev afbrudt"]])
        self.assertEqual(self.js("hdoing(v, '')", "subagent"), ["Sender en subagent af sted"])

    def header(self, *steps):
        """What the status card says for a log: (a test is running, else what a wait is for)."""
        return self.js("(logLines = v, [!!xpTest(), waitsFor()])", [f"[23:44:{i:02}]     {x}" for i, x in enumerate(steps)])[0]

    def test_a_wait_says_what_it_is_for(self):
        ordered, wait = "⇄ worker bad om testkørsel uden sandkasse (#4)", "▸ wait_agent: op til 300 s"
        job = '▸ job_output: {"job_id": "pwsh-1"}'
        self.assertTrue(self.header(ordered)[0])
        self.assertTrue(self.header(ordered, job, "» jeg venter", wait, "  worker arbejder ... 24 min")[0])
        self.assertTrue(self.header(ordered, "▸ read: a.py", wait)[0])
        self.assertFalse(self.header(ordered, wait, "▸ read: a.py")[0])             # it does something else meanwhile
        for over in ("⇄ testen bestod", "⇄ testen fejlede", "⇄ testen afbrudt: ny bestilt"):
            self.assertEqual(self.header(ordered, wait, over, job, wait), [False, "Venter på et baggrundsjob"])
        started, done = "🧩 subagent agent-1 startet: find x", "🧩 subagent agent-1 færdig (0:42 min): svaret"
        self.assertEqual(self.header(started, wait), [False, "Venter på sin subagent"])
        self.assertEqual(self.header(started, done, wait), [False, "Venter på et baggrundsjob"])

    def test_a_wait_for_the_test_in_the_log(self):
        order = "⇄ worker bad om testkørsel uden sandkasse (#4) · venter på testresultat, op til 30 min"
        beat = "  worker arbejder ... 73 min · venter på testresultat · 2 min af op til 30 min"
        self.assertTrue(self.header(order, beat)[0])
        self.assertEqual(self.js("kind(v).t", beat.strip(), "worker arbejder ... 73 min · mellem modelkald"),
                         ["venter på testresultat · 2 min af op til 30 min", "worker arbejder ... 73 min · mellem modelkald"])

    def test_the_milestones_own_tests_are_not_a_tool(self):
        """After the documentation no worker is at it: the orchestrator runs the milestone's tests again."""
        hlog = lambda *steps: self.js("(logLines = v, hlog())", [f"[23:44:{i:02}] {x}" for i, x in enumerate(steps)])[0]
        docs, again = "Dokumenterer milepælen ...", "  kører milepælens gate igen efter dokumentationen ..."
        self.assertEqual(hlog(docs)[0], "plan")
        self.assertEqual((hlog(docs, again)[0], hlog(docs, again)[3]), ("test", "Kører milepælens tests igen"))
        r = hlog(docs, again, "  gate M15.T1: bestået", "  gate M15.T3: bestået")
        self.assertIn("tester milepælen", r[1])
        self.assertEqual(r[3], "Senest: M15.T3 bestået")
        green = ("  gate M15.T3: bestået", "  ✔ milepælens gate er stadig grøn efter dokumentationen")
        self.assertIsNone(hlog(docs, again, *green))
        self.assertEqual(hlog(docs, again, *green, "✔ milepæl dokumenteret og committet", "Giver workeren karakter for milepælen ...")[3],
                         "Giver workeren karakter for milepælen")

    def waits(self, *lines):
        """What a pause of 300 s after these log lines says."""
        return self.js("(v.forEach(l => waitNote(logWait, l)), waitText(logWait, 300))", list(lines))[0]

    def test_a_pause_tells_what_it_is_for_and_how_long(self):
        order, asked = "▸ pwsh: python .orch\\logs\\bridge\\koer_test.py", "⇄ worker bad om testkørsel uden sandkasse (#5)"
        test, job = "på testresultat op til 5 min", "på et baggrundsjob op til 5 min"
        self.assertEqual(self.waits(order, asked, '▸ job_output: {"job_id": "x"}'), test)
        self.assertEqual(self.waits(asked, "▸ pwsh: git status"), test)          # the test still runs
        self.assertEqual(self.waits(asked, "⇄ testen bestod", order + " --vent ab12"), test)
        self.assertEqual(self.waits(asked, "⇄ testen fejlede", "▸ pwsh: python lang.py"), job)
        self.assertEqual(self.waits("🧩 subagent agent-1 startet: x"), "på en subagent op til 5 min")
        self.assertEqual(self.waits(asked, "🧩 subagent agent-1 startet: x", "🧩 subagent agent-1 færdig (0:42 min): y"), test)
        self.assertEqual(self.waits(asked, "▶ M1.T2 Ny opgave"), "op til 5 min")
        self.assertEqual(self.js("waitText({}, v)", 20, 60, 90, 120, 600, None),
                         ["op til 20 s", "op til 1 min", "op til 1,5 min", "op til 2 min", "op til 10 min", "op til 30 s"])

    def test_a_pause_does_not_look_like_a_subagent(self):
        self.assertEqual(self.log("▸ wait_agent: op til 120 s"), [("⏳", "venter", "op til 120 s")])
        self.assertEqual(self.js("hdoing(v, '')", "wait_agent", "venter"), ["Holder pause og venter"] * 2)


if __name__ == "__main__":
    unittest.main()
