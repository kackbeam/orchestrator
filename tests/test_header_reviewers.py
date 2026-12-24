"""The lines at the left of the page's header: who reviews what. They must say what the run really does."""
import json, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import webview


class Reviewers(unittest.TestCase):
    def ask(self, settings, run=None):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
            rows = webview.reviewers(Path(d), run or {})
        self.models = {r["key"]: r["model"] for r in rows}
        return {r["key"]: r["who"] for r in rows}

    def test_a_project_with_nothing_chosen(self):
        self.assertEqual(self.ask({}), {"test": "deepseek", "milestone": "deepseek", "fail": "deepseek",
                                        "worker": "claude", "guard": "deepseek"})

    def test_the_chosen_models(self):
        r = self.ask({"planner": "claude", "claude_model": "opus", "test_reviewer": "nvidia", "test_review_nvidia_model": "a/b",
                      "worker_score": "deepseek"})
        self.assertEqual((r["test"], r["worker"], r["guard"]), ("nvidia", "deepseek", "claude"))
        self.assertEqual((self.models["test"], self.models["guard"]), ("a/b", "claude-opus"))

    def test_claude_as_test_reviewer(self):
        self.assertEqual((self.ask({"test_reviewer": "claude"})["test"], self.models["test"]), ("claude", "claude-sonnet"))
        self.ask({"test_reviewer": "claude", "test_review_claude_model": "haiku"})
        self.assertEqual(self.models["test"], "claude-haiku")
        self.assertEqual(self.ask({"test_reviewer": "claude", "cloud": "off"})["test"], "off")

    def test_a_local_project_shows_no_cloud_reviewer(self):
        r = self.ask({"planner": "local", "cloud": "off", "guard_auto": "0"})
        self.assertEqual(r, {"test": "off", "milestone": "off", "fail": "off", "worker": "calc", "guard": "you"})
        self.assertEqual(self.ask({"cloud": "off", "test_reviewer": "local"})["test"], "local")
        self.assertEqual(self.ask({"cloud": "off", "test_reviewer": "gemini"})["test"], "off")

    def test_claude_judges_for_a_local_planner(self):
        self.assertEqual(self.ask({"planner": "local"})["guard"], "claude")

    def test_what_is_turned_off(self):
        r = self.ask({"review_tests": "0", "review_milestone": "0", "worker_score": "0"})
        self.assertEqual((r["test"], r["milestone"], r["fail"], r["worker"]), ("off",) * 4)
        r = self.ask({"review_tests": "0"})
        self.assertEqual((r["test"], r["milestone"], r["fail"]), ("off", "deepseek", "deepseek"))

    def test_a_run_shows_what_it_runs_with_not_what_is_saved_for_later(self):
        run = {"picked": {"test_reviewer": "nvidia"}, "planner": "claude", "worker": "dsh", "no_cloud": False}
        r = self.ask({"test_reviewer": "gemini", "planner": "deepseek", "cloud": "off"}, run)
        self.assertEqual((r["test"], r["milestone"], r["guard"]), ("nvidia", "deepseek", "claude"))


if __name__ == "__main__":
    unittest.main()
