"""💡 sheet: the list of wishes is redrawn after Slet and Prøv igen, although the clicked button still has focus."""
import json, re, shutil, subprocess, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import check

NODE = shutil.which("node")

# A page with only the list in it. Its buttons are read from the HTML, and like on a PC a clicked button gets the focus.
DOM = r"""
let toasts = [], answer = null, buttons = [];
const list = {html: "", draws: 0, get innerHTML(){ return this.html; },
  set innerHTML(h){ this.html = h; this.draws++; document.activeElement = null;
    buttons = [...h.matchAll(/<button data-(w[a-z])="([^"]*)">/g)].map(m => ({kind: m[1], dataset: {[m[1]]: m[2]}})); },
  contains: x => buttons.includes(x),
  querySelectorAll: q => buttons.filter(b => q === `[data-${b.kind}]`)};
const document = {activeElement: null}, $ = q => q === "#wishl" ? list : null;
const esc = x => String(x), hhmm = x => String(x), toast = m => toasts.push(m);
const post = async () => { if (answer.error) throw new Error(answer.error); return answer; };
let wishEdit = null;
const click = async (kind, id) => { const b = buttons.find(b => b.kind === kind && b.dataset[kind] === id); document.activeElement = b; await b.onclick(); };
"""


@unittest.skipUnless(NODE, "node is not installed")
class WishListTest(unittest.TestCase):
    WISHES = [{"id": "a", "text": "print the log", "at": 1, "status": "waiting"},
              {"id": "b", "text": "dark mode", "at": 2, "status": "deferred", "note": "no room"}]

    def js(self, steps):
        page = check.page_script((ROOT / "webview.py").read_text(encoding="utf-8"))
        code = (DOM + re.search(r"^function wishList\(.*?^}", page, re.S | re.M)[0]
                + f"\nlet state = {{wishes: {json.dumps(self.WISHES)}}};\n(async () => {{ wishList(state);\n{steps}\n}})();")
        r = subprocess.run([NODE, "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_a_deleted_wish_disappears(self):
        html = self.js(f"answer = {{wishes: {json.dumps(self.WISHES[1:])}}}; await click('wd', 'a'); console.log(JSON.stringify(list.html));")
        self.assertNotIn("print the log", html)
        self.assertIn("dark mode", html)

    def test_a_retried_wish_waits_again(self):
        again = [self.WISHES[0], {**self.WISHES[1], "status": "waiting", "note": ""}]
        html = self.js(f"answer = {{wishes: {json.dumps(again)}}}; await click('wr', 'b'); console.log(JSON.stringify(list.html));")
        self.assertNotIn("udsat", html)
        self.assertNotIn("Prøv igen", html)

    def test_an_error_shows_the_newest_list(self):
        """The wish was planned while the sheet was open: the poll has the new status, but could not draw it."""
        planned = [{**self.WISHES[0], "status": "planned", "milestone": "M4"}, self.WISHES[1]]
        html, toasts = self.js(f"state.wishes = {json.dumps(planned)}; answer = {{error: 'x'}}; await click('wd', 'a');"
                               " console.log(JSON.stringify([list.html, toasts]));")
        self.assertIn("planlagt i M4", html)
        self.assertEqual(toasts, ["Fejl: x"])

    def test_a_waiting_wish_tells_why_it_was_not_taken(self):
        html = self.js("state.wishes[0].note = 'ikke plads i M4: M er fuld'; wishList(state); console.log(JSON.stringify(list.html));")
        self.assertIn("⏳ venter, ikke plads i M4: M er fuld", html)

    def test_the_poll_does_not_draw_under_a_focused_button(self):
        """A redraw between mouse down and mouse up would lose the click."""
        self.assertEqual(self.js("document.activeElement = buttons[0]; wishList(state); const n = list.draws;"
                                 " document.activeElement = null; wishList(state); console.log(JSON.stringify([n, list.draws]));"), [1, 2])


if __name__ == "__main__":
    unittest.main()
