"""One status poll at a time, and the big button at the top while the planner works."""
import json, re, shutil, subprocess, sys, tempfile, time, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import check, webview

NODE = shutil.which("node")
PAGE = check.page_script((ROOT / "webview.py").read_text(encoding="utf-8"))


def part(start, end=r"^}"):
    return re.search(rf"^{start}.*?{end}", PAGE, re.S | re.M)[0]


def node(code):
    r = subprocess.run([NODE, "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=30)
    if r.returncode:
        raise AssertionError(r.stderr)
    return json.loads(r.stdout)


# The server's log grows by one line per call. Time is simulated: every timer and answer runs in order of its time.
CLOCK = r"""
let now = 0, seq = 0, jobs = [], asked = 0, open = 0, most = 0, fed = [], size = 0;
const setTimeout = (f, ms) => { jobs.push({at: now + ms, id: ++seq, f}); return seq; }, clearTimeout = id => { jobs = jobs.filter(j => j.id !== id); };
const fetch = u => { const from = +/log_pos=(-?\d+)/.exec(u)[1]; asked++; most = Math.max(most, ++open); size++; const to = size;
  return new Promise(ok => setTimeout(() => { open--; ok({status: 200, json: async () => ({milestones: [], plan_sig: "", log: {text: Array.from({length: to - Math.max(0, from)}, (_, i) => Math.max(0, from) + i), pos: to}, live: null})}); }, 400)); };
const document = {hidden: false}, console2 = console, PAGE_VER = "", PAGE_PID = "", todoTick = () => {}, render = () => {}, $ = () => ({});
let logPos = 0, liveName = "", livePos = 0, planPart = {sig: ""}, fails = 0;
const logFeed = t => fed.push(...t);
const run = async until => { for (;;) { jobs.sort((a, b) => a.at - b.at || a.id - b.id); if (!jobs.length || jobs[0].at > until) break;
  const j = jobs.shift(); now = j.at; j.f(); await new Promise(r => setImmediate(r)); } now = until; };
"""


@unittest.skipUnless(NODE, "node is not installed")
class Poll(unittest.TestCase):
    def poll(self, clicks):
        return node(CLOCK + part(r"let pollTimer", r"\nfunction pollSoon[^\n]*") + "\n" + part(r"async function poll\(") + f"""
            (async () => {{ poll(); for (const at of {json.dumps(clicks)}) {{ await run(at); pollSoon(300); }}
              await run(60000); console.log(JSON.stringify({{most, asked, twice: fed.length - new Set(fed).size}})); }})();""")

    def test_a_click_does_not_start_a_second_loop(self):
        """Every click on Start, Pause or Nødstop started one more loop, and two at once drew the same log lines twice."""
        quiet = self.poll([])
        for clicks in ([5000], [5000, 9000, 9100, 9200], [100, 200, 2300]):     # also while an answer is on its way
            with self.subTest(clicks=clicks):
                got = self.poll(clicks)
                self.assertEqual((got["most"], got["twice"]), (1, 0))
                self.assertLessEqual(got["asked"], quiet["asked"] + len(clicks) + 1)

    def test_a_click_is_answered_soon(self):
        self.assertGreater(self.poll([500, 1000, 3000])["asked"], self.poll([])["asked"])

    def test_nobody_else_starts_the_poll(self):
        self.assertEqual(len(re.findall(r"setTimeout\(poll\b", PAGE)), 1)
        self.assertEqual(len(re.findall(r"^\s*poll\(\);", PAGE, re.M)), 1)


@unittest.skipUnless(NODE, "node is not installed")
class PlannerButton(unittest.TestCase):
    def draw(self, busy, later=0):
        code = "\n".join((part(r"function esc\(", "$"), part(r"const hcap =|^function hcap\(", "$"), part(r"function mmss\(", "$"), part(r"let plBtn", r"^}")))
        return node(f"""let t = 1e6; Date.now = () => t; const e = {{hidden: true, innerHTML: "", title: ""}}, $ = () => e; {code}
            const busy = {json.dumps(busy)}; plannerNow(busy); t += {later} * 1000; plannerNow(busy);
            console.log(JSON.stringify([e.hidden, e.innerHTML.replace(/<[^>]*>/g, "|")]));""")

    def test_shown_while_the_planner_works(self):
        hidden, text = self.draw({"kind": "plan", "text": "planlægning af næste milepæl", "seconds": 65})
        self.assertFalse(hidden)
        for words in ("PLANLÆGGER", "Planlægning af næste milepæl", "1:05"):
            self.assertIn(words, text)

    def test_the_clock_runs_between_two_polls(self):
        self.assertIn("1:08", self.draw({"kind": "tip", "text": "dokumentation af milepælen", "seconds": 65}, later=3)[1])

    def test_hidden_when_it_is_the_worker_or_a_reviewer(self):
        self.assertTrue(self.draw(None)[0])
        self.assertTrue(self.draw({"kind": "review", "text": "review (M1.T1 test)", "seconds": 5})[0])


class PlannerState(unittest.TestCase):
    def test_the_page_is_told_with_every_poll(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            orch = Path(tmp) / ".orch"
            (orch / "logs").mkdir(parents=True)
            (orch / "plan.json").write_text(json.dumps({"goal": "g", "milestones": []}), encoding="utf-8")
            self.assertIsNone(webview.project_state(orch)["planner_busy"])
            (orch / "PLANNER_TIP.json").write_text(json.dumps({"status": "working", "started": time.time() - 9}), encoding="utf-8")
            busy = webview.project_state(orch)["planner_busy"]
            self.assertEqual((busy["kind"], busy["text"]), ("tip", "tip til projektet"))
            self.assertGreaterEqual(busy["seconds"], 9)


if __name__ == "__main__":
    unittest.main()
