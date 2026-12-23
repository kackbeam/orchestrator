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
            ("const TOOLICON", r"  subagent:[^\n]*"), (r"function toolName\(", ""), (r"function reTool\(", "}"), (r"function kind\(", "}"),
            (r"function toolCls\(", "}"), ("const HDOC", r"function hdoing\(.*?^}"),
            (r"function hms\(", ""), (r"function xpTest\(", "}"), (r"function waitsFor\(", "}"))]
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

    def test_a_pause_does_not_look_like_a_subagent(self):
        self.assertEqual(self.log("▸ wait_agent: op til 120 s"), [("⏳", "venter", "op til 120 s")])
        self.assertEqual(self.js("hdoing(v, '')", "wait_agent", "venter"), ["Holder pause og venter"] * 2)


if __name__ == "__main__":
    unittest.main()
