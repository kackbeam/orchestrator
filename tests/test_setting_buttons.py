"""The three buttons at the top of ⚙: planner, worker and cloud, run in node with the functions from the page."""
import json, re, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import webview


@unittest.skipUnless(shutil.which("node"), "node mangler")
class SettingButtons(unittest.TestCase):
    def chips(self, *settings):
        src = Path(webview.__file__).read_text(encoding="utf-8")
        fns = "\n".join(re.search(rf"^function {n}\(.*?^}}", src, re.S | re.M).group(0) for n in ("isGo", "cloudModelOf", "savedPicks", "statChips"))
        fns += "\n" + re.search(r"^const PLN = .*$", src, re.M).group(0)
        esc = re.search(r"^(?:const esc\b|function esc\().*$", src, re.M).group(0)   # the page's own: it takes only text
        js = f"{esc}\nconst mDisp = x => x;\n{fns}\n" \
             f"console.log(JSON.stringify({json.dumps(settings)}.map(v => statChips(v, {{dsh_default: 'std'}}, {{}}))));"
        r = subprocess.run(["node", "-"], input=js, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return [[re.sub(r"<.*?>", "", x[1]) for x in c] for c in json.loads(r.stdout)]

    def test_the_worker_button_shows_the_model_that_does_the_work(self):
        only, auto, off, claude = self.chips(
            {"planner": "gemini", "cloud": "only", "cloud_provider": "gemini", "cloud_model": "gemini-helium", "dsh_model": "qwen"},
            {"cloud": "auto", "cloud_provider": "nvidia", "dsh_model": "qwen", "cloud_max": "7"},
            {"planner": "local", "local_model": "lok", "cloud": "off"}, {"worker": "claude", "cloud": "auto"})
        self.assertEqual(only, ["🧠 Gemini · gemini-3.8-flash", "🛠 dsh · gemini-helium", "☁ kun sky · maks 4"])
        self.assertEqual(auto[1:], ["🛠 dsh · qwen", "☁ ved fejl · nvidia/nemotron-3.5-super-vl-120b-a12b · maks 7"])
        self.assertEqual(off, ["🧠 Lokal · lok", "🛠 dsh · std", "☁ fra"])
        self.assertEqual(claude[1:], ["🛠 claude · claude-opus", "☁ kun til reviews"])

    def test_a_model_from_another_provider_is_not_shown(self):
        a, b = self.chips({"cloud": "only", "cloud_provider": "nvidia", "cloud_model": "gemini-helium"},
                          {"cloud": "only", "cloud_provider": "deepseek", "cloud_model": "gemini-helium", "deepseek_model": "deepseek-v4-pro"})
        self.assertEqual((a[1], b[1]), ("🛠 dsh · nvidia/nemotron-3.5-super-vl-120b-a12b", "🛠 dsh · deepseek-v4-pro"))


class StoppedProject(unittest.TestCase):
    def picks(self, settings):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(webview, "_dsh_models", lambda: ([], "std")):
            (Path(d) / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
            return webview.picks(Path(d))

    def test_the_header_gets_the_saved_planner_and_worker(self):
        self.assertEqual(self.picks({"planner": "local", "local_model": "a", "dsh_model": "b", "cloud": "off", "budget_day": "2"}),
                         {"settings": {"planner": "local", "local_model": "a", "dsh_model": "b", "cloud": "off"}, "dsh_default": "std"})
        self.assertEqual(self.picks({}), {"settings": {}, "dsh_default": "std"})


if __name__ == "__main__":
    unittest.main()
