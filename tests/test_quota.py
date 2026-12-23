"""A cloud model whose quota is used up (HTTP 429): it is seen, and the task moves on to another model."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import orchestrator as o

QUOTA = '429 [{"error":{"code":429,"message":"You exceeded your current quota"}}]'


class Quota(unittest.TestCase):
    def events(self, *events):
        final = {}
        lines = [json.dumps(e) for e in events]
        with tempfile.TemporaryDirectory() as d, mock.patch.object(o, "say"):
            o.follow_events(iter(lines), Path(d) / "events.jsonl", final)
        return final

    def test_the_final_events_reason_is_read(self):
        final = self.events({"type": "text", "text": "Jeg retter filen."},
                            {"type": "final", "reason": {"kind": "error", "error": {"message": QUOTA}}})
        self.assertIn("429", final["quota"])
        self.assertIn("429", final["error"])          # the pool pauses the model
        self.assertEqual(final["answer"], "Jeg retter filen.")

    def test_other_endings_are_no_quota_error(self):
        for reason in ("done", None, {"kind": "completed"}, {"kind": "error", "error": {"message": "tool crashed"}}):
            final = self.events({"type": "text", "text": "HTTP 429 er håndteret i koden"}, {"type": "final", "reason": reason})
            self.assertNotIn("quota", final)

    def move(self, pool, pick, fallback, **env):
        with mock.patch.object(o, "cloud_pool", return_value=pool), mock.patch.object(o, "mark_cloud_down") as down, \
             mock.patch.object(o, "notify"), \
             mock.patch.object(o, "pick_cloud", return_value=(pick, [])), mock.patch.dict(os.environ, env), \
             mock.patch.object(o, "cloud_fallback", return_value=fallback) as back:
            if not env:
                os.environ.pop("ORCH_NO_FALLBACK", None)
            return o.leave_quota_cloud(SimpleNamespace(), QUOTA), down, back

    def test_important_messages_are_kept_for_the_web_page(self):
        import webview
        with tempfile.TemporaryDirectory() as d, mock.patch.object(o, "SPENT_FILE", Path(d) / "spent.json"), \
             mock.patch.object(o, "notify_target", return_value=None):
            o.notify("skiftede model", 3, "error")
            o.notify("milepæl færdig", 3, "done")
            o.notify("skiftede model", 3, "error")
            o.notify("budget brugt", 4, "budget")
            self.assertEqual([n["msg"] for n in webview.recent_notices(Path(d))], ["budget brugt", "skiftede model"])
            with mock.patch.object(webview.time, "time", return_value=4e9):
                self.assertEqual(webview.recent_notices(Path(d)), [])

    def test_the_log_shows_no_price_that_is_not_known(self):
        self.assertEqual(o.price_text(0.0, "nvidia"), "gratis")
        self.assertEqual(o.price_text(0.0, "gemini"), "pris ukendt")
        self.assertEqual(o.price_text(0.1234, "deepseek"), "ca. $0.123")

    def test_a_worker_chosen_during_a_run_is_reported_until_the_run_uses_it(self):
        import json, webview
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "settings.json").write_text(json.dumps({"dsh_model": "b", "review_tests": "0"}), encoding="utf-8")
            self.assertIsNone(webview.worker_next(Path(d), {}))
            self.assertIsNone(webview.worker_next(Path(d), {"picked": {"dsh_model": "b"}}))
            n = webview.worker_next(Path(d), {"picked": {"dsh_model": "a"}})
            self.assertEqual((n["changed"], n["dsh_model"]), (["dsh_model"], "b"))

    def test_the_pool_is_used_before_deepseek(self):
        moved, down, back = self.move([1], ("gemini", "other", "why"), True)
        self.assertTrue(moved)
        down.assert_called_once()
        back.assert_not_called()

    def test_without_another_model_it_is_deepseek_or_nothing(self):
        self.assertTrue(self.move([], None, True)[0])
        self.assertFalse(self.move([1], None, False)[0])
        self.assertFalse(self.move([], None, True, ORCH_NO_FALLBACK="1")[0])


if __name__ == "__main__":
    unittest.main()
