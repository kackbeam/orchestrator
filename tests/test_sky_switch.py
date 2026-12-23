"""The "kun sky" switch in the page's header: what it shows. No server, no model."""
import json, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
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

    def test_no_switch_when_claude_does_the_tasks(self):
        self.assertIsNone(self.ask({"worker": "claude", "cloud": "only"}))


if __name__ == "__main__":
    unittest.main()
