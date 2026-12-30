"""The "kun sky" switch in the page's header: what it shows. No server, no model."""
import json, os, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import orchestrator as o
import webview


class SkyOnly(unittest.TestCase):
    def ask(self, settings, run=None):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
            return webview.sky_only(Path(d), run or {})

    def test_the_saved_choice_counts_over_how_the_run_was_started(self):
        self.assertIs(self.ask({"cloud": "only"}, {"cloud_only": False}), True)
        self.assertIs(self.ask({"cloud": "off"}, {"cloud_only": True}), False)

    def test_without_a_saved_choice_the_run_decides(self):
        self.assertIs(self.ask({}, {"cloud_only": True}), True)
        self.assertIs(self.ask({}), False)

    def test_only_for_reviews_is_not_kun_sky(self):
        self.assertIs(self.ask({"cloud": "reviews"}, {"cloud_only": True}), False)

    def test_no_switch_when_claude_does_the_tasks(self):
        self.assertIsNone(self.ask({"worker": "claude", "cloud": "only"}))


class OnlyForReviews(unittest.TestCase):
    """"Kun til reviews": the local model does every task, and cloud models review as when the cloud is on."""
    REV = {"cloud": "reviews", "worker": "dsh", "planner": "opencode", "test_reviewer": "nvidia", "milestone_reviewer": "nvidia:a/b",
           "fail_reviewer": "opencode:hy4-flash", "guard_judge": "opencode:hy4-flash"}

    def test_it_can_be_saved(self):
        self.assertIsNone(webview.clean_settings({"cloud": "reviews"})[1])

    def test_the_run_starts_the_reviews_but_no_cloud_worker(self):
        said = []
        for only, enabled, starts in ((True, True, True), (True, False, False)):
            with mock.patch.multiple(o, WORKER="dsh", REVIEWS_ONLY=only, REVIEWER=None, CLOUD=False, load_user_env=mock.DEFAULT, say=said.append), \
                    mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "x"}):
                o.start_cloud(None, enabled)
                self.assertEqual(o.REVIEWER is not None, starts)
                self.assertFalse(o.CLOUD)
                self.assertFalse(o.is_cloud({"id": "M1.T1", "worker": "cloud"}))   # a task the planner marked stays local too
        self.assertIn("Cloud-worker: slået fra. Skyen bruges kun til reviews", said)

    def test_an_old_kun_sky_does_not_stay(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "settings.json"
            f.write_text(json.dumps({"cloud": "reviews"}), encoding="utf-8")
            with mock.patch.dict(os.environ, {"ORCH_CHILD": "1", "ORCH_CLOUD_ONLY": "1"}), mock.patch.object(o, "settings_file", return_value=f):
                self.assertEqual(o._apply_settings()["cloud"], "reviews")
                self.assertNotIn("ORCH_CLOUD_ONLY", os.environ)

    def test_the_page_shows_the_same_reviewers_as_with_the_cloud_on(self):
        show = lambda cloud: webview._reviewers({**self.REV, "cloud": cloud}, {})
        self.assertEqual(show("reviews"), show("auto"))
        self.assertNotEqual(show("reviews"), show("off"))

    def test_a_task_marked_for_the_cloud_is_shown_as_local(self):
        t = {"worker": "cloud", "status": "pending"}
        self.assertTrue(webview.ran_where(t)["cloud"])
        self.assertFalse(webview.ran_where(t, local=True)["cloud"])
        self.assertFalse(webview.ran_where({**t, "status": "done", "runs": [{"cloud": False}]})["cloud"])
        self.assertTrue(webview.ran_where({**t, "status": "done", "runs": [{"cloud": True}]}, local=True)["cloud"])
        with tempfile.TemporaryDirectory() as d:
            for s, want in (({"cloud": "reviews"}, True), ({"cloud": "off"}, True), ({"cloud": "auto"}, False), ({}, False),
                            ({"cloud": "reviews", "worker": "claude"}, False)):
                (Path(d) / "settings.json").write_text(json.dumps(s), encoding="utf-8")
                self.assertIs(webview.local_worker_of(Path(d)), want, s)


@unittest.skipUnless(shutil.which("node"), "node mangler")
class Pickers(unittest.TestCase):
    """The worker and cloud menus of the page, run in node."""

    def rows(self, kind, settings):
        src = Path(webview.__file__).read_text(encoding="utf-8")
        part = src[src.index("const isStrata ="):src.index("  const favReady = favLoad();")]
        data = {"settings": settings, "options": {"dsh": ["strata-a", "b"], "cloud_models": {"nvidia": ["n/one"]}}}
        js = (f"const niceModel = x => x, cloudModelOf = s => s.cloud_model || '', lastRun = null, setData = {json.dumps(data)};\n{part}\n"
              f"  return items; }}\nqpOpen({json.dumps(kind)}).then(x => console.log(JSON.stringify(x)));")
        r = subprocess.run(["node", "-"], input=js, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return [x for x in json.loads(r.stdout) if "ch" in x]

    def test_the_choice_is_in_the_menu_and_marked(self):
        cur = [x["ch"] for x in self.rows("cloud", {"worker": "dsh", "cloud": "reviews"}) if x["cur"]]
        self.assertEqual(cur, [{"cloud": "reviews"}])

    def test_another_local_model_keeps_the_reviews(self):
        for cloud, want in (("reviews", "reviews"), ("off", "off"), ("only", "reviews")):
            rows = self.rows("worker", {"worker": "dsh", "cloud": cloud, "dsh_model": "b"})
            pick = [x for x in rows if x["label"] == "🖥 strata-a"][0]
            self.assertEqual(pick["ch"]["cloud"], want)
            self.assertEqual(pick["note"], "uden sky-reviews" if want == "off" else "med sky-reviews")
            self.assertEqual([x["label"] for x in rows if x["cur"]], ["☁ DeepSeek Flash"] if cloud == "only" else ["🖥 b"])

    def test_a_local_worker_keeps_the_reviews_unless_all_is_local(self):
        def pick(**s):
            return [x["ch"]["cloud"] for x in self.rows("worker", {"dsh_model": "b", **s}) if x["label"] == "🖥 strata-a"][0]
        self.assertEqual(pick(worker="dsh", cloud="only", planner="opencode"), "reviews")
        self.assertEqual(pick(worker="dsh", planner="deepseek"), "reviews")          # nothing chosen: the cloud is on
        self.assertEqual(pick(worker="claude", planner="claude", cloud="auto"), "reviews")
        self.assertEqual(pick(worker="claude", planner="claude", cloud="off"), "off")   # the user turned the cloud off
        self.assertEqual(pick(worker="dsh", cloud="only", planner="local"), "off")   # everything stays on the PC


if __name__ == "__main__":
    unittest.main()
