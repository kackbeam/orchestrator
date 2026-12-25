"""The computer's new dashboard. The old view must stay as it was, so nothing in the new one may reach it."""
import ast, json, re, shutil, subprocess, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import check

NODE = shutil.which("node")
SOURCE = (ROOT / "webview.py").read_text(encoding="utf-8")
PAGE = next(ast.literal_eval(n.value) for n in ast.parse(SOURCE).body
            if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "PAGE")
CSS = PAGE.split("🖥 the computer's new dashboard", 1)[1].split("</style>", 1)[0].split("*/", 1)[1]
HEAD = PAGE.split("</style>", 1)[1].split("</head>", 1)[0]


class ComputerPage(unittest.TestCase):
    def test_no_style_reaches_the_old_view(self):
        css = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
        rules = re.findall(r"([^{}]+)\{[^{}]*\}", css)
        self.assertGreater(len(rules), 50)
        for rule in rules:
            for sel in re.sub(r"\([^)]*\)", "", rule).split(","):
                with self.subTest(selector=sel.strip()):
                    self.assertRegex(sel.strip(), r"^(\.dk |\.dkc\b|#dk)")

    def test_the_old_view_has_none_of_its_parts(self):
        body = PAGE.split("</head><body>", 1)[1].split("<script>", 1)[0]
        self.assertNotRegex(body, r'id="dk|id="p-home"|id="p-more"')
        self.assertIn("\nif (DK) dkStart();\nelse if (DK_CAN) mkEl(`<button id=\"dknew\"", PAGE)

    def test_both_views_have_a_way_to_the_other(self):
        self.assertIn('$("#dkold").onclick = () => dkView(true);', PAGE)
        self.assertIn('$("header .row")).onclick = () => dkView(false);', PAGE)

    def test_every_old_tab_is_in_the_menu(self):
        old = set(re.findall(r'data-p="(\w+)"', PAGE.split("<nav>", 1)[1].split("</nav>", 1)[0]))
        tabs = re.search(r"^const DK_TABS = (\[.*\]);$", PAGE, re.M)[1]
        more = re.search(r"^const MORE = (\[.*?\]\]);$", PAGE, re.M | re.S)[1]
        self.assertEqual(old - {x[0] for x in json.loads(tabs) + json.loads(more)}, set())


@unittest.skipUnless(NODE, "node is not installed")
class WhichView(unittest.TestCase):
    def view(self, mouse, saved, agent="Windows NT 10.0", phone=False):
        script = "\n".join(re.findall(r"<script>(.*?)</script>", HEAD, re.S))
        r = subprocess.run([NODE, "-"], capture_output=True, text=True, encoding="utf-8", timeout=30, input=f"""
            const on = {{}}, saved = {json.dumps(saved)};
            const run = new Function("matchMedia", "navigator", "sessionStorage", "localStorage", "document", {json.dumps(script)});
            run(q => ({{matches: q.includes("coarse") ? {json.dumps(phone)} : {json.dumps(mouse)}}}), {{userAgent: {json.dumps(agent)}}}, {{getItem: () => null}},
                {{get orchPc() {{ if (saved === "blocked") throw new Error("no storage"); return saved; }}}},
                {{documentElement: {{classList: {{toggle: (c, v) => on[c] = v}}}}}});
            console.log(JSON.stringify(on));""")
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_a_computer_gets_the_new_view_until_the_old_one_is_chosen(self):
        self.assertEqual(self.view(True, None), {"ph": False, "dk": True})
        self.assertEqual(self.view(True, "new"), {"ph": False, "dk": True})
        self.assertEqual(self.view(True, "old"), {"ph": False, "dk": False})
        self.assertEqual(self.view(True, "blocked"), {"ph": False, "dk": True})

    def test_a_phone_and_a_tablet_never_get_it(self):
        self.assertEqual(self.view(False, None, phone=True), {"ph": True, "dk": False})
        self.assertEqual(self.view(False, None), {"ph": False, "dk": False})


if __name__ == "__main__":
    unittest.main()
