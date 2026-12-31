"""The phone's own dashboard. It is built from the computer's elements, so nothing in it may reach the computer's page."""
import ast, json, re, shutil, subprocess, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import check

NODE = shutil.which("node")
SOURCE = (ROOT / "webview.py").read_text(encoding="utf-8")
PAGE = next(ast.literal_eval(n.value) for n in ast.parse(SOURCE).body
            if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "PAGE")
CSS = PAGE.split("📱 the phone's own dashboard", 1)[1].split("/* ====", 1)[0].split("*/", 1)[1]   # up to the computer's part


class PhonePage(unittest.TestCase):
    def test_no_style_reaches_the_computer(self):
        css = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
        rules = re.findall(r"([^{}]+)\{[^{}]*\}", css)
        self.assertGreater(len(rules), 50)
        for rule in rules:
            for sel in re.sub(r"\([^)]*\)", "", rule).split(","):
                with self.subTest(selector=sel.strip()):
                    self.assertRegex(sel.strip(), r"^(\.ph |\.phc\b|\.phl\b|#ph|#p-home\b|#p-more\b)")

    def test_the_computer_page_has_none_of_its_parts(self):
        body = PAGE.split("</head><body>", 1)[1].split("<script>", 1)[0]
        for part in ('id="p-home"', 'id="p-more"', 'id="p-think"', 'data-p="think"', 'id="phnav"', 'id="phbar"'):
            self.assertNotIn(part, body)
        self.assertIn("\nif (PH) phStart();\n", PAGE)

    def test_the_thoughts_have_a_tab_on_the_phone_and_stay_in_live_on_the_computer(self):
        live = PAGE.split('id="p-live"', 1)[1].split('id="p-todo"', 1)[0]
        self.assertIn('id="lb-think"', live)
        start = PAGE.split("function phStart(){", 1)[1].split("\nif (PH) phStart();", 1)[0]
        self.assertIn('id="p-think"></div>`, main).append($("#lb-think"))', start)
        self.assertEqual(PAGE.count('.append($("#lb-think"))'), 1)

    def test_three_gauges(self):
        shown = re.search(r"([^\n{}]*)\{display:block\} \.ph #ramg", CSS)[1]
        self.assertEqual(re.findall(r"#(\w+)", shown), ["ctxg", "planng", "vramg"])

    def test_the_phone_says_stop_and_the_computer_says_pause(self):
        self.assertIn('PH ? "⏹ Stop" : "⏸ Pause"', PAGE)
        self.assertIn('id="pause">⏸ Pause<', PAGE)
        self.assertIn('data-a="pause">${PH ? "⏹ Stop" : "⏸ Pause"}</button>', PAGE)   # the project picker
        self.assertIn(".ph #fbtn button.armed{word-spacing:normal}", CSS)   # "Tryk igen for at stoppe" must not get a line per word


@unittest.skipUnless(NODE, "node is not installed")
class PhoneScript(unittest.TestCase):
    def js(self, code):
        page = check.page_script(SOURCE)
        part = re.search(r"^const PH_SUB = .*?(?=^function phDraw)", page, re.S | re.M)[0]
        r = subprocess.run([NODE, "-"], input=f"let logLines = [], pane = 'home', went = []; const esc = s => s;\n{part}\n{code}",
                           capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_news_are_the_lines_worth_knowing_newest_first(self):
        log = ["[10:00:00] ▶ M1.T1 Start (forsøg 1)", "[10:01:00]     ▸ read: a.py", "[10:02:00]     ⇄ testen fejlede",
               "[10:03:00]     » RESULTAT: ```json {", '[10:03:30]     ✘ værktøj fejlede: {"name": "FsError"}', "[10:04:00]   ... worker arbejder ...", "[10:05:00] ✔ M1.T1 bestået og committet"]
        html = self.js(f"logLines = {json.dumps(log)}; console.log(JSON.stringify(phNews()));")
        self.assertEqual(re.findall(r"<time>(.*?)</time>", html), ["10:05", "10:02", "10:00"])
        self.assertEqual(re.findall(r'<p class="(.*?)">', html), ["ok", "bad", ""])

    def test_a_swipe_goes_to_the_next_tab_and_stops_at_the_ends(self):
        run = ("$ = () => ({classList: {add(){}, remove(){}}}); phGo = p => { went.push(p); pane = p; };"
               "for (let i = 0; i < 9; i++) phStep(1); phStep(-1); pane = 'reviews'; phStep(-1); console.log(JSON.stringify(went)); process.exit(0);")
        self.assertEqual(self.js("var $; " + run), ["plan", "log", "live", "think", "todo", "crew", "more", "crew", "more"])

    def flips(self, *changes):
        base = {"on": True, "running": True, "busy": False, "pane": "live", "phase": "think", "idle": 10000, "stayed": 5000, "follow": True, "log": False, "mine": False}
        return self.js(f"console.log(JSON.stringify({json.dumps([{**base, **c} for c in changes])}.map(phFlipTo))); process.exit(0);")

    def test_auto_shows_the_thoughts_while_it_thinks_and_live_while_it_works(self):
        self.assertEqual(self.flips({}, {"pane": "think"}, *({"pane": "think", "phase": p} for p in ("say", "tool", "wait", "prompt", "idle")), {"phase": "say"}),
                         ["think", "", "live", "live", "live", "", "", ""])

    def test_auto_leaves_the_user_alone(self):
        self.assertEqual(self.flips({"idle": 9999}, {"stayed": 4999}, {"follow": False}, {"busy": True}, {"on": False}, {"running": False},
                                    *({"pane": p} for p in ("log", "todo", "home", "plan", "more"))), [""] * 11)

    def test_auto_shows_the_log_and_leaves_it_again_only_when_it_chose_it(self):
        self.assertEqual(self.flips({"log": True}, {"log": True, "pane": "think"}, {"log": True, "pane": "log", "mine": True}, {"pane": "log", "mine": True},
                                    {"pane": "log", "mine": True, "phase": "wait"}, {"pane": "log", "mine": True, "phase": "prompt"}, {"pane": "log"},
                                    {"log": True, "pane": "todo"}, {"log": True, "idle": 9999}, {"pane": "log", "mine": True, "follow": False}),
                         ["log", "log", "", "think", "live", "", "", "", "", ""])

    def test_auto_really_opens_the_log_when_a_test_has_run(self):
        run = ("const document = {querySelector: s => s.startsWith('nav') ? {click(){ const p = s.match(/data-p=.(\\w+)/)[1]; went.push(p); pane = p; phLogMine = false; }} : null,"
               " activeElement: null, visibilityState: 'visible'}, localStorage = {}, getSelection = () => '', state = {running: true}, lfollow = {think: true, act: true}, follow = {log: true};"
               "let lphase = 'think'; const xpTest = () => null, tick = () => { phTouch = phSince = 0; phFlip(); }; pane = 'think'; phWork = 'think';"
               "logLines = ['[10:00:00]     ⇄ testen bestod']; tick(); logLines.push('[10:01:00]     ⇄ testen fejlede'); tick(); const mine = phLogMine; tick(); phLogAt = 0; tick();"
               "console.log(JSON.stringify([went, mine])); process.exit(0);")
        self.assertEqual(self.js(run), [["log", "think"], True])

    def test_only_a_test_and_the_next_task_call_for_the_log(self):
        yes = ["[10:00:00]     ⇄ worker bad om testkørsel uden sandkasse (#1) · venter på testresultat, op til 30 min", "[10:00:01]     ⇄ testen bestod",
               "[10:00:01]     ⇄ testen fejlede", "[10:00:02]   test: python tests/test_a.py", "[10:00:03] ▶ M2.T4 Tasterne (forsøg 1) 🛠 dsh · model"]
        no = ["[10:00:03] ▶ M2.T4 Tasterne (forsøg 2) 🛠 dsh · model", "[10:00:04]     ▸ pwsh: python tests/test_a.py", "[10:00:05]   ☁ review (M2.T3 fejlet test) ...",
              "[10:00:06]     genbruger workerens beståede testkørsel (bridge1): intet er ændret siden", "[10:00:07] ✔ M2.T3 bestået og committet",
              "[10:00:08] ▶ Starter Bailey, som stod i kø fra websiden (i et nyt vindue).", "[10:00:09]     » test: jeg venter"]
        got = self.js(f"const r = {json.dumps(yes + no)}.map(l => {{ logLines = [l]; return phLogLine() !== ''; }}); console.log(JSON.stringify(r)); process.exit(0);")
        self.assertEqual(got, [True] * len(yes) + [False] * len(no))

    def test_auto_runs_on_the_phone_only(self):
        start = PAGE.split("function phStart(){", 1)[1].split("\nif (PH) phStart();", 1)[0]
        self.assertIn("setInterval(phFlip, 1000);", start)
        self.assertEqual(PAGE.count("setInterval(phFlip"), 1)


if __name__ == "__main__":
    unittest.main()
