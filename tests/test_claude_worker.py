"""Claude Code as the worker for every task (worker = claude, model opus or haiku).

No Claude call and no network: the CLI run is replaced, and only our own handling is checked.
Run: python -m unittest tests.test_claude_worker
"""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import orchestrator as o  # noqa: E402
import webview  # noqa: E402

LIMIT = {"is_error": True, "result": "You've hit your limit · resets 3pm"}


class ChooseWorker(unittest.TestCase):
    def test_settings_accept_opus_and_haiku_only(self):
        for m in ("opus", "haiku"):
            s, err = webview.clean_settings({"worker": "claude", "claude_worker_model": m})
            self.assertIsNone(err)
            self.assertEqual(s, {"worker": "claude", "claude_worker_model": m})
        self.assertIsNotNone(webview.clean_settings({"claude_worker_model": "gpt"})[1])

    def test_worker_has_its_own_model_setting(self):
        env = {"ORCH_CLAUDE_MODEL": "sonnet", "ORCH_CLAUDE_WORKER_MODEL": "haiku"}
        with mock.patch.dict(os.environ, env):
            with mock.patch.object(o, "WORKER", "claude"):
                self.assertEqual(o.worker_model_name(), "claude-haiku")
            with mock.patch.object(o, "WORKER", "dsh"):   # escalation follows the planner's Claude model
                self.assertEqual(o.claude_worker_label(), "claude-sonnet")

    def test_opus_is_the_default_and_gets_bigger_tasks(self):
        with mock.patch.dict(os.environ, {"ORCH_CLAUDE_WORKER_MODEL": ""}), mock.patch.object(o, "WORKER", "claude"):
            self.assertEqual(o.claude_worker_model(), "opus")
            opus = o.task_size()
            os.environ["ORCH_CLAUDE_WORKER_MODEL"] = "haiku"
            self.assertGreater(opus[0], o.task_size()[0])

    def test_every_attempt_runs_on_claude_and_none_in_the_cloud(self):
        with mock.patch.object(o, "WORKER", "claude"):
            self.assertTrue(o.on_claude({"attempts": 1, "worker": "cloud"}))
            self.assertFalse(o.is_cloud({"worker": "cloud"}))

    def test_cloud_is_only_used_for_reviews(self):
        with mock.patch.object(o, "WORKER", "claude"), mock.patch.object(o, "REVIEWER", None), \
             mock.patch.object(o, "CLOUD", False), mock.patch.object(o, "load_user_env"), mock.patch.object(o, "say"), \
             mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "x"}):
            o.start_cloud(None, False)
            self.assertIsNone(o.REVIEWER)
            o.start_cloud(None, True)
            self.assertIsNotNone(o.REVIEWER)
            self.assertFalse(o.CLOUD)


class SubscriptionLimit(unittest.TestCase):
    def test_uses_the_reset_time_claude_code_reports(self):
        self.assertEqual(o.claude_limit_until(LIMIT, {"status": "rejected", "resetsAt": 5000}, 1000), 5060)

    def test_waits_half_an_hour_without_a_reset_time(self):
        self.assertEqual(o.claude_limit_until(LIMIT, {}, 1000), 2800)
        self.assertEqual(o.claude_limit_until(LIMIT, {"status": "rejected", "resetsAt": 10}, 1000), 2800)

    def test_other_endings_are_not_a_limit(self):
        self.assertIsNone(o.claude_limit_until({"result": "RESULTAT: usage limit tested"}, {"status": "allowed"}, 1000))
        self.assertIsNone(o.claude_limit_until({"is_error": True, "result": "Credit balance is too low"}, {}, 1000))
        self.assertIsNone(o.claude_limit_until({}, {}, 1000))

    def test_limit_does_not_count_as_an_attempt(self):
        calls = []

        def run(st, task, note):
            calls.append((task["attempts"], note))
            o.CLAUDE_LIMIT_UNTIL = time.time() + 99 if len(calls) == 1 else None
            return "RESULTAT: ok"
        st = mock.Mock(proj=Path("."))
        task = {"id": "M1.T1", "title": "t"}
        with mock.patch.object(o, "WORKER", "claude"), mock.patch.object(o, "run_worker", run), \
             mock.patch.object(o, "wait_for_claude") as wait, mock.patch.object(o, "say"), \
             mock.patch.object(o, "task_base", return_value="b"), mock.patch.object(o, "has_changes", return_value=True), \
             mock.patch.object(o, "run_test", return_value=(True, "")), mock.patch.object(o, "git", return_value=""), \
             mock.patch.object(o, "foreign_commits_note", return_value="b"), \
             mock.patch.object(o, "guard_check", return_value=None), mock.patch.object(o, "review_test", return_value=None):
            o.execute_task(st, None, None, task)
        wait.assert_called_once()
        self.assertEqual([c[0] for c in calls], [1, 1])
        self.assertIn("fortsæt derfra", calls[1][1])
        self.assertEqual((task["status"], task["attempts"]), ("done", 1))
        self.assertEqual(task["runs"][-1]["claude"], "claude-opus")

    def test_missing_login_asks_the_user_and_does_not_count(self):
        n = []

        def run(st, task, note):
            n.append(task["attempts"])
            o.CLAUDE_LOGIN = True
            return "Failed to authenticate"
        task = {"id": "M1.T1", "title": "t"}
        with mock.patch.object(o, "WORKER", "claude"), mock.patch.object(o, "run_worker", run), \
             mock.patch.object(o, "CLAUDE_LOGIN", False), mock.patch.object(o, "CLAUDE_LIMIT_UNTIL", None), \
             mock.patch.object(o, "say"), mock.patch.object(o, "task_base", return_value="b"), \
             mock.patch.object(o, "check_reload"), mock.patch.object(o, "ask", side_effect=["r", "q"]) as ask:
            with self.assertRaises(SystemExit):
                o.execute_task(mock.Mock(), None, None, task)
        self.assertIn("ikke logget ind", ask.call_args[0][0])
        self.assertEqual((n, task["attempts"]), ([1, 1], 0))

    def test_login_errors_are_recognised(self):
        self.assertTrue(o.CLAUDE_LOGIN_RE.search("Failed to authenticate: OAuth session expired and could not be refreshed"))
        self.assertFalse(o.CLAUDE_LOGIN_RE.search("API Error: 529 Overloaded"))

    def test_new_settings_are_noticed_while_waiting(self):
        with mock.patch.object(o, "check_pause", return_value=False), mock.patch.object(o, "notify"), \
             mock.patch.object(o, "say"), mock.patch.object(o, "check_reload", side_effect=SystemExit(o.RELOAD_EXIT)):
            with self.assertRaises(SystemExit):
                o.wait_for_claude(None, {"id": "M1.T1"}, time.time() + 60)

    def test_no_answer_from_claude_is_an_infrastructure_error(self):
        self.assertTrue(o.INFRA_RE.search("(intet svar fra Claude-worker)"))


class PageLabels(unittest.TestCase):
    def test_claude_wins_over_the_planned_cloud_mark(self):
        t = {"worker": "cloud", "status": "done", "runs": [{"claude": "claude-haiku"}]}
        self.assertEqual(webview.ran_where(t), {"cloud": False, "claude": "claude-haiku", "opencode": ""})
        self.assertEqual(webview.ran_where({"worker": "cloud", "status": "pending"}, "claude-opus")["claude"], "claude-opus")
        old = {"worker": "cloud", "status": "done", "runs": [{"cloud": True}]}
        self.assertEqual(webview.ran_where(old, "claude-opus"), {"cloud": True, "claude": "", "opencode": ""})

    def test_statistics_name_the_claude_model(self):
        log = ("===== 2026-12-22 10:00:00 orchestrator startet =====\n"
               "[10:00:00] Worker: claude (claude-haiku, dit abonnement)\n"
               "[10:00:01] ▶ M1.T1 Titel (forsøg 1) 🟠 claude-haiku\n"
               "[10:00:30]     🟠 Claude Code: 7 trin, 10 input-tokens\n"
               "[10:00:40] ✔ M1.T1 bestået og committet\n")
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "orchestrator.log"
            f.write_text(log, encoding="utf-8")
            a = webview._parse_attempts(f, [], "")
        self.assertEqual([(x["model"], x["steps"], x["end"], x["cloud"]) for x in a], [("claude-haiku", 7, "ok", False)])

    def test_project_worker_from_settings(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "settings.json"
            f.write_text(json.dumps({"worker": "claude"}), encoding="utf-8")
            self.assertEqual(webview.claude_worker_of(Path(d)), "claude-opus")
            f.write_text(json.dumps({"worker": "dsh", "claude_worker_model": "haiku"}), encoding="utf-8")
            self.assertEqual(webview.claude_worker_of(Path(d)), "")


if __name__ == "__main__":
    unittest.main()
