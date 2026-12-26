"""The provider of a model on the web page: in the model test's results and in the worker picker. Run in node with the page's own functions."""
import json, re, shutil, subprocess, sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import webview

SRC = Path(webview.__file__).read_text(encoding="utf-8")


def fn(name):
    return re.search(rf"^(?:async )?function {name}\(.*?^}}", SRC, re.S | re.M).group(0)


def line(start):
    return re.search(rf"^{re.escape(start)}.*$", SRC, re.M).group(0)


def test_of(kind, model, case="W4", score=90, type="worker", **more):
    return {"type": type, "kind": kind, "model": model, "case": case, "score": score, "suite": "v2", "date": "2026-12-24 21:00", "secs": 60, **more}


@unittest.skipUnless(shutil.which("node"), "node mangler")
class ModelProviders(unittest.TestCase):
    def js(self, code):
        r = subprocess.run(["node", "--input-type=module", "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def bench(self, results, expr, speed=()):
        parts = [line("const esc") if re.search(r"^const esc\b", SRC, re.M) else line("function esc("), line("const BPROV"), line("const withProv"), line("function mDisp"),
                 line("function scCls"), *map(fn, ("niceModel", "bsortFn", "benchAgg", "benchBest", "benchCompareHtml", "bestChanges"))]
        return self.js("\n".join(parts) + f"""
const benchData = {{results: {json.dumps(results)}}}, speedData = {{results: {json.dumps(list(speed))}}}, bsuite = "v2", bsort = "score";
const BCASES = {{planner: ["P1"], worker: ["W4"]}}, suiteOf = x => x.suite, hcap = s => s, dur = s => s + " s";
console.log(JSON.stringify({expr}));""")

    def test_the_same_model_at_two_providers_is_two_results(self):
        got = self.bench([test_of("nvidia", "moonshotai/kimi-k3.1-pro", score=60), test_of("opencode", "kimi-k3.1-pro", score=97), test_of("cloud", "deepseek-flash"),
                          test_of("gemini", "gemini-3.8-flash", score=80), test_of("local", "qwen4-35b-64k", score=70)],
                         'benchAgg("worker").map(m => [m.name, m.prov, m.avg])')
        self.assertEqual(got, [["☁ Kimi K3.1 Pro", "OpenCode Go", 97], ["☁ DeepSeek Flash", "DeepSeek", 90], ["☁ Gemini 3.8 Flash", "Google", 80],
                               ["🖥 Qwen4 35B · 64k", "", 70], ["☁ Kimi K3.1 Pro", "NVIDIA", 60]])

    def test_the_best_is_used_at_the_provider_that_was_best(self):
        got = self.bench([test_of("opencode", "glm-5.3-flash", score=97), test_of("nvidia", "z-ai/glm-5.3-flash", score=60)],
                         '[bestChanges("worker", benchBest("worker")), withProv(benchBest("worker"))]')
        self.assertEqual(got, [{"worker": "dsh", "cloud_provider": "opencode", "cloud_model": "glm-5.3-flash"}, "GLM 5.3 Flash (OpenCode Go)"])

    def test_the_comparison_keeps_them_apart(self):
        html = self.bench([test_of("nvidia", "z-ai/glm-5.3-flash", "P1", 50, "planner"), test_of("opencode", "glm-5.3-flash", score=97), test_of("deepseek", "deepseek-flash", "P1", 40, "planner"),
                           test_of("cloud", "deepseek-flash", score=30)], "benchCompareHtml()",
                          [{"model": "z-ai/glm-5.3-flash", "provider": "NVIDIA", "tps": 11}, {"model": "glm-5.3-flash", "provider": "OpenCode Go", "tps": 222},
                           {"model": "deepseek-flash", "provider": "DeepSeek (sky)", "tps": 333}])
        rows = [[re.sub(r"<.*?>", "", c).strip() for c in re.findall(r"<td>(.*?)</td>", r)] for r in re.findall(r"<tr>(<td>.*?)</tr>", html)]
        got = {r[0].replace(" ★🧠", "").replace(" ★🛠", ""): r[1:4] for r in rows}
        self.assertEqual(got, {"☁ GLM 5.3 Flash NVIDIA": ["501/3", "–", "11"], "☁ GLM 5.3 Flash OpenCode Go": ["–", "971/3", "222"],
                               "☁ DeepSeek Flash DeepSeek": ["401/3", "301/3", "333"]})   # one row: "deepseek" and "cloud" are the same provider

    def test_the_worker_picker_has_a_heading_for_each_provider(self):
        parts = [line("const esc") if re.search(r"^const esc\b", SRC, re.M) else line("function esc("), line("let favs"), *map(line, ("async function favLoad", "function favKey")),
                 *map(fn, ("niceModel", "isGo", "cloudModelOf", "favHeart", "favClicks", "qpOpen"))]
        html = self.js("\n".join(parts) + """
const box = {innerHTML: "", querySelectorAll: () => [], classList: {add(){}, remove(){}}}, $ = () => box, state = null, lastRun = null;
let setData = {settings: {worker: "dsh", cloud: "only", cloud_provider: "opencode", cloud_model: "hy4-flash"}, options: {dsh: ["qwen4-35b-64k"],
  cloud_models: {nvidia: ["z-ai/glm-5.3-flash"], gemini: ["gemini-3.8-flash"], opencode: ["glm-5.3-flash", "hy4-flash"]}}};
const isStrata = () => false, strataInUse = () => ({}), priceTag = () => "", scoreTxt = () => "", ctxTxt = () => "", thinkTxt = () => "", thinkTip = () => "", cnt = () => "", speedTxt = () => "";
globalThis.fetch = async () => ({ok: false, json: async () => ({})});
await qpOpen("worker");
console.log(JSON.stringify(box.innerHTML));""")
        rows = [(h or re.sub(r"<.*?>", "", b).strip()) for h, b in re.findall(r'<div class="qg">(.*?)</div>|<span class="nm">(.*?)</span>', html)]
        self.assertEqual(rows[3:12], ["Sky · DeepSeek (alle opgaver)", "☁ DeepSeek Flash", "Sky · OpenCode Go (abonnement, alle opgaver)", "☁ GLM 5.3 Flash", "☁ Hy4 Flash ✓",
                                      "Sky · NVIDIA (gratis, alle opgaver)", "☁ GLM 5.3 Flash", "Sky · Google Gemini (gratis kvote, alle opgaver)", "☁ Gemini 3.8 Flash"])


if __name__ == "__main__":
    unittest.main()
