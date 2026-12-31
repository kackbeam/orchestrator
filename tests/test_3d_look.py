"""The shared 3D look only adds light and shadow: it must never move or recolour anything, and it stands before the phone's and computer's own styles."""
import re, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import webview

START, END = "the 3D look on every tab", "the phone's own dashboard"


class ThreeDLook(unittest.TestCase):
    def setUp(self):
        a = webview.PAGE.index("/*", webview.PAGE.rindex("\n", 0, webview.PAGE.index(START)))
        self.css = re.sub(r"/\*.*?\*/", "", webview.PAGE[a:webview.PAGE.index("/* ====", webview.PAGE.index(START))], flags=re.S)

    def test_it_stands_before_the_phones_own_styles(self):
        self.assertLess(webview.PAGE.index(START), webview.PAGE.index(END))

    def test_it_sets_only_shadows(self):
        names = set(re.findall(r"[{;]\s*([a-z-]+)\s*:(?!:)", self.css))
        self.assertEqual({n for n in names if not n.startswith("--s-")}, {"box-shadow"})

    def test_every_shadow_used_is_defined_and_can_be_turned_off(self):
        used = set(re.findall(r"var\((--s-[a-z]+)\)", self.css))
        root, forced = self.css.split("@media (forced-colors:active)")
        self.assertTrue(used)
        self.assertEqual(used, set(re.findall(r"(--s-[a-z]+):", root)))
        self.assertEqual(used, set(re.findall(r"(--s-[a-z]+):none", forced)))


if __name__ == "__main__":
    unittest.main()
