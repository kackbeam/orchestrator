"""The To-do tab shows the current item first: task lists put now/pending/done in that order, the step log is reversed."""
import json, re, shutil, subprocess, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import check

NODE = shutil.which("node")


@unittest.skipUnless(NODE, "node is not installed")
class TodoOrderTest(unittest.TestCase):
    def js(self, expression, *values):
        page = check.page_script((ROOT / "webview.py").read_text(encoding="utf-8"))
        parts = [re.search(rf"^{start}.*?^{end}", page, re.S | re.M)[0] for start, end in (
            (r"const TDRANK = ", r"^}"),)]
        code = "\n".join(parts) + f"\nconsole.log(JSON.stringify({json.dumps(values)}.map(v => {expression})));"
        r = subprocess.run([NODE, "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def order(self, items):
        """The item labels in display order, with each item's original index kept for its key."""
        return self.js("tdFlip(v, x => x.s).map(p => p[0].t + '#' + p[1])", items)[0]

    def test_current_task_comes_first_then_pending_then_done(self):
        plan = [{"t": "a", "s": "done"}, {"t": "b", "s": "done"}, {"t": "c", "s": "now"},
                {"t": "d", "s": "open"}, {"t": "e", "s": "open"}]
        # now first, then the two pending in order, then the two done in order; original index after '#'
        self.assertEqual(self.order(plan), ["c#2", "d#3", "e#4", "a#0", "b#1"])

    def test_cancelled_sinks_to_the_bottom(self):
        self.assertEqual(self.order([{"t": "x", "s": "skip"}, {"t": "y", "s": "now"}, {"t": "z", "s": "done"}]),
                         ["y#1", "z#2", "x#0"])

    def test_a_plain_list_keeps_its_order(self):
        plain = [{"t": "1", "s": "plain"}, {"t": "2", "s": "plain"}, {"t": "3", "s": "plain"}]
        self.assertEqual(self.order(plain), ["1#0", "2#1", "3#2"])

    def test_equal_status_is_stable(self):
        self.assertEqual(self.order([{"t": "a", "s": "done"}, {"t": "b", "s": "done"}, {"t": "c", "s": "done"}]),
                         ["a#0", "b#1", "c#2"])

    def test_the_plan_is_above_the_steps(self):
        page = check.page_script((ROOT / "webview.py").read_text(encoding="utf-8"))
        body = page[page.index("const TDRANK = "):page.index('$("#todo").addEventListener("toggle"')]
        data = {"todos": [{"t": "own", "s": "pending"}], "steps": [{"t": "step", "s": "done", "c": 1}],
                "plan": {"c": 2, "items": [{"t": "point", "s": "open", "n": 1, "subs": []}]}}
        code = ("const seen = [], el = {classList: {toggle(){}}}, $ = () => el, state = null, todoMoreSteps = false, todoOpen = {};\n"
                "const mdl = String, tdItem = () => '', tdSec = k => { seen.push(k); return k; };\n" + body +
                f"\nrenderTodo({json.dumps(data)}); console.log(JSON.stringify(seen));")
        r = subprocess.run([NODE, "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(json.loads(r.stdout or "null"), ["todos", "plan", "steps"], r.stderr)


if __name__ == "__main__":
    unittest.main()
