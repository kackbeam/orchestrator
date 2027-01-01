"""❤️ Favourite models: saved on the PC, and first in every list where a model is chosen."""
import json, re, shutil, subprocess, sys, unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import check, orch_common

NODE = shutil.which("node")
PAGE = check.page_script((ROOT / "webview.py").read_text(encoding="utf-8"))


def fn(name):
    return re.search(rf"^(?:async )?function {name}\(.*?^}}", PAGE, re.S | re.M)[0]


def line(start):
    return re.search(rf"^{re.escape(start)}.*$", PAGE, re.M)[0]


class Saved(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "model-favorites.json"
        p = mock.patch.object(orch_common, "FAVORITES_FILE", self.file)
        p.start()
        self.addCleanup(p.stop)

    def test_on_and_off(self):
        self.assertEqual(orch_common.favorites(), [])
        orch_common.set_favorite("opencode:hy4-flash", True)
        orch_common.set_favorite("nvidia:z-ai/glm-5.3-flash", True)
        self.assertEqual(orch_common.set_favorite("local+sky:qwen3.8:27b", True),
                         ["opencode:hy4-flash", "nvidia:z-ai/glm-5.3-flash", "local+sky:qwen3.8:27b"])
        orch_common.set_favorite("opencode:hy4-flash", True)     # twice is once
        orch_common.set_favorite("nvidia:z-ai/glm-5.3-flash", False)
        self.assertEqual(orch_common.favorites(), ["local+sky:qwen3.8:27b", "opencode:hy4-flash"])

    def test_antigravity_can_be_a_favorite(self):
        self.assertEqual(orch_common.set_favorite("antigravity:agy-gemini-helium", True), ["antigravity:agy-gemini-helium"])

    def test_only_models_are_saved(self):
        for bad in (None, 7, "", "hy4-flash", "other:x", "local:", "local:<b>", "claude:" + "x" * 200):
            with self.subTest(bad), self.assertRaises(ValueError):
                orch_common.set_favorite(bad, True)
        self.assertFalse(self.file.exists())

    def test_a_broken_file_is_an_empty_list(self):
        for text in ("{", "7", '{"a": 1}', '[1, null, "x"]'):
            with self.subTest(text):
                self.file.write_text(text, encoding="utf-8")
                self.assertEqual(orch_common.favorites(), [])


PICKER = """
const box = {innerHTML: "", scrollTop: 0, scrollHeight: 0, hearts: [], classList: {add(){}, remove(){}},
  querySelectorAll(q){ return q !== "button.fv" ? [] : this.hearts = [...this.innerHTML.matchAll(/data-fav="(.*?)"/g)].map(m => ({dataset: {fav: m[1]}})); }};
const $ = () => box, state = null, lastRun = null, said = [], toast = t => said.push(t);
const isStrata = () => false, strataInUse = () => ({}), priceTag = () => "", scoreTxt = () => "", ctxTxt = () => "", thinkTxt = () => "", thinkTip = () => "", cnt = () => "", speedTxt = () => "";
const REVS = {test: ["Test", ""], guard: ["Snydvagt", ""]}, PLN = {nvidia: "NVIDIA", gemini: "Gemini", opencode: "OpenCode Go"};
let saved = FAVS;
globalThis.fetch = async u => ({ok: u === "/api/favorites", json: async () => ({favorites: saved})});
const post = async (u, b) => ({favorites: saved = saved.filter(x => x !== b.model).concat(b.on ? [b.model] : [])});
let setData = {settings: {worker: "dsh", cloud: "off", dsh_model: "qwen4-35b-64k", test_reviewer: "claude"}, options: {dsh: ["qwen4-35b-64k"], ollama: ["qwen4-35b-64k:latest"],
  cloud_models: {deepseek: ["deepseek-flash"], nvidia: ["z-ai/glm-5.3-flash"], gemini: ["gemini-3.8-flash"], opencode: ["glm-5.3-flash", "hy4-flash"]}}};
"""


@unittest.skipUnless(NODE, "node is not installed")
class Lists(unittest.TestCase):
    def js(self, favs, code):
        parts = [line("function esc("), line("let favs"), line("async function favLoad"), line("function favKey"), line("const REV_KEY"), line("const REV_ON"),
                 *map(fn, ("niceModel", "isGo", "cloudModelOf", "favHeart", "favClicks", "favOptions", "revItems", "qpOpen"))]
        r = subprocess.run([NODE, "--input-type=module", "-"], input="\n".join(parts) + PICKER.replace("FAVS", json.dumps(favs)) + code,
                           capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def rows(self, html):
        """The list as [heading or label, heart]; the heart is None on a choice that is not a model."""
        got = []
        for head, label, heart in re.findall(r'<div class="qg">(.*?)</div>|<span class="nm">(.*?)</span>.*?</button>(?:<button[^>]*>([♥♡])</button>|<i></i>)', html):
            got.append(head or [label.replace(" ✓", ""), heart or None])
        return got

    def test_favourites_are_first_for_worker_and_planner(self):
        favs = ["opencode:glm-5.3-flash", "local:qwen4-35b-64k", "claude:opus", "nvidia:gone"]
        for kind in ("worker", "planner"):
            with self.subTest(kind):
                rows = self.rows(self.js(favs, f'await qpOpen("{kind}"); console.log(JSON.stringify(box.innerHTML));'))
                self.assertEqual([r[0] if isinstance(r, list) else r for r in rows[:4]],
                                 ["❤️ Favoritter", "☁ GLM 5.3 Flash", "🖥 Qwen4 35B", "🟠 Claude · Opus"])
                self.assertIsInstance(rows[4], str)      # then the usual list, with the favourites in their places too
                hearts = [r[0] for r in rows[4:] if isinstance(r, list) and r[1] == "♥"]
                self.assertEqual(sorted(hearts), sorted(["☁ GLM 5.3 Flash", "🖥 Qwen4 35B", "🟠 Claude · Opus"]))   # not NVIDIA's of the same name

    def test_no_heading_without_favourites(self):
        self.assertNotIn("❤️ Favoritter", self.js([], 'await qpOpen("worker"); console.log(JSON.stringify(box.innerHTML));'))

    def test_a_click_on_the_heart_moves_it_up_at_once(self):
        first, then, last = self.js([], """await qpOpen("worker"); const got = [box.innerHTML];
            await box.hearts.find(b => b.dataset.fav === "opencode:hy4-flash").onclick(); got.push(box.innerHTML);
            await box.hearts[0].onclick(); got.push(box.innerHTML); console.log(JSON.stringify(got));""")
        self.assertEqual(self.rows(then)[:2], ["❤️ Favoritter", ["☁ Hy4 Flash", "♥"]])
        self.assertEqual(last, first)

    def test_a_choice_that_is_not_a_model_has_no_heart(self):
        rows = self.rows(self.js([], 'await qpOpen("cloud"); console.log(JSON.stringify(box.innerHTML));'))
        self.assertEqual([r[1] for r in rows[1:4]], [None, None, None])
        rows = self.rows(self.js([], 'await qpOpen("rev:guard"); console.log(JSON.stringify(box.innerHTML));'))
        self.assertEqual([r[0] for r in rows if isinstance(r, list) and r[1] is None], ["🧠 Samme som planlæggeren", "👤 Spørg altid mig"])

    def test_the_reviewers_share_the_favourites(self):
        rows = self.rows(self.js(["claude:opus", "opencode:hy4-flash"], 'setData.settings.cloud = "auto"; await qpOpen("rev:test"); console.log(JSON.stringify(box.innerHTML));'))
        self.assertEqual([r[0] for r in rows[1:3]], ["🟠 Claude · Opus", "☁ Hy4 Flash"])

    def test_a_plain_list_gets_a_group_first(self):
        got = self.js([], """favs = ["claude:opus", "deepseek:deepseek-flash", "local:qwen4-35b-64k", "nvidia:gone", "opencode:glm-5.3-flash"];
            globalThis.document = {createElement: () => ({append(...x){ this.kids = x; }})};
            const opt = v => ({value: v, textContent: v, cloneNode(){ return opt(v); }});
            const sel = {options: ["deepseek", "claude:opus", "opencode:glm-5.3-flash", "local:qwen4-35b-64k:latest"].map(opt), prepend(g){ this.first = g; }};
            favOptions(sel); const bare = {options: [opt("claude:haiku")], prepend(){ throw 1; }}; favOptions(bare);
            console.log(JSON.stringify([sel.first.label, sel.first.kids.map(o => o.textContent)]));""")
        self.assertEqual(got, ["❤️ Favoritter", ["claude:opus", "deepseek", "local:qwen4-35b-64k:latest", "opencode:glm-5.3-flash · OpenCode Go"]])


if __name__ == "__main__":
    unittest.main()
