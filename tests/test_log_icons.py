"""❔ Hvad betyder ikonerne? under Mere explains every sign the log can show."""
import ast, json, re, unittest
from pathlib import Path

SOURCE = (Path(__file__).resolve().parent.parent / "webview.py").read_text(encoding="utf-8")
PAGE = next(ast.literal_eval(n.value) for n in ast.parse(SOURCE).body
            if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "PAGE")


class LogIcons(unittest.TestCase):
    def setUp(self):
        self.groups = json.loads(re.search(r"^const LOG_ICONS = (\[.*?\]\]\]);$", PAGE, re.M | re.S)[1])
        self.explained = [i for _, rows in self.groups for i, _ in rows]

    def test_every_sign_in_the_log_is_explained(self):
        tools = re.search(r"const TOOLICON = \{(.*?)\};", PAGE, re.S)[1]
        code = PAGE.split("function reTool(", 1)[1].split("let logCtxLast", 1)[0]
        signs = re.search(r"const sym = \[(.*?)\];\n", code, re.S)[1]
        used = set(re.findall(r':"([^"]+)"', tools)) | set(re.findall(r'\bi: ?"([^"]+)"', code))
        used |= {i for _, i, _ in json.loads(f"[{signs}]")} | {"🔧"}
        self.assertGreater(len(used), 35)
        self.assertEqual(used - set(self.explained), set())

    def test_each_sign_has_one_line(self):
        self.assertEqual(len(self.explained), len(set(self.explained)))
        self.assertTrue(all(text.strip() for _, rows in self.groups for _, text in rows))

    def test_the_phone_and_the_computer_both_have_the_row(self):
        for start in ("function phStart(){", "function dkStart(){"):
            body = PAGE.split(start, 1)[1].split("\n}\n", 1)[0]
            self.assertIn("ICON_ROW", body)
            self.assertIn('$("#iconhelp").onclick = iconHelp', body)


if __name__ == "__main__":
    unittest.main()
