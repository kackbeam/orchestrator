"""The test review: while the worker is still at it, by the chosen model, and without documentation findings
sending a task back. Also what a test may see and when it counts as passed."""
import json, os, subprocess, sys, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import orchestrator as o
import webview

IMPORTANT = {"severity": "important", "file": "tests/test_a.py", "problem": "kan ikke fejle", "fix": "sammenlign tallet",
             "about": "product"}


class Reviewer:
    label, model = "x", "m"

    def __init__(self, *answers):
        self.answers, self.calls, self.asked = list(answers), 0, []

    def review(self, st, what, system, user, schema):
        self.calls += 1
        self.asked.append(user)
        return {"summary": "s", "findings": self.answers.pop(0) if self.answers else []}


class Project(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for a in (["init", "-q"], ["config", "user.email", "t@example.invalid"], ["config", "user.name", "t"]):
            self.git(*a)
        (self.root / ".gitignore").write_text(".orch/\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "start")
        logs = self.root / ".orch" / "logs"
        logs.mkdir(parents=True)
        self.st = SimpleNamespace(proj=self.root, dir=logs.parent, logs=logs, data={"goal": "g", "milestones": []}, save=lambda: None)
        self.task = {"id": "M1.T1", "title": "t", "prompt": "p", "done_when": "d", "test": "python tests\\test_a.py",
                     "files": ["tests/test_a.py", "app.py"], "attempts": 1, "base": self.git("rev-parse", "HEAD")}
        self.write_test("print(1)")
        for name in ("say", "notify"):
            p = mock.patch.object(o, name)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch("builtins.print")
        p.start()
        self.addCleanup(p.stop)

    def git(self, *a):
        return subprocess.run(["git", "-C", str(self.root), *a], capture_output=True, text=True, check=True).stdout.strip()

    def write_test(self, text):
        (self.root / "tests").mkdir(exist_ok=True)
        (self.root / "tests" / "test_a.py").write_text(text + "\n", encoding="utf-8")

    def answer(self, reviewer, ok=True):
        """One test run through the bridge: (exit code, output) as the worker gets them."""
        b = o.TestBridge(self.st, self.task)
        b.dir.mkdir(exist_ok=True)
        with mock.patch.object(o, "TEST_REVIEWER", reviewer), mock.patch.object(o, "REVIEWER", None), \
                mock.patch.object(o, "exec_test", return_value=(ok, "output")):
            b._answer("r")
        code, _, out = (b.dir / "result-r.txt").read_text(encoding="utf-8").partition("\n")
        return int(code), out


class InTheBridge(Project):
    def test_findings_reach_the_worker_once(self):
        rv = Reviewer([IMPORTANT], [IMPORTANT])
        code, out = self.answer(rv)
        self.assertEqual(code, 4)
        self.assertIn("kan ikke fejle -> sammenlign tallet", out)
        self.assertEqual(self.answer(rv), (0, "output"))       # the same test again: no new review
        self.assertEqual(rv.calls, 1)
        self.write_test("assert 1 == 1")
        self.assertEqual(self.answer(rv), (0, "output"))       # what is new now waits for the milestone review
        self.write_test("assert 2 == 2")
        self.assertEqual(self.answer(rv), (0, "output"))
        self.assertEqual(rv.calls, 2)

    def test_a_finding_that_is_not_solved_comes_once_more(self):
        new = dict(IMPORTANT, problem="et nyt problem")
        rv = Reviewer([IMPORTANT], [dict(IMPORTANT, again=1), new], [dict(IMPORTANT, again=1)])
        self.answer(rv)
        self.assertNotIn("FINDINGS THE WORKER WAS TOLD TO FIX", rv.asked[0])
        self.write_test("assert 1 == 1")
        code, out = self.answer(rv)
        self.assertEqual(code, 4)
        self.assertIn("stadig ikke løst", out)
        self.assertIn("kan ikke fejle", out)
        self.assertNotIn("et nyt problem", out)
        self.assertIn("1. tests/test_a.py: kan ikke fejle", rv.asked[1])
        self.write_test("assert 2 == 2")
        self.assertEqual(self.answer(rv)[0], 0)
        self.assertEqual(rv.calls, 2)

    def test_a_wrong_number_is_a_new_finding(self):
        for n in (0, 2, -1, "x", None):
            with self.subTest(n=n):
                self.task.pop("_test_review", None)
                rv = Reviewer([IMPORTANT], [dict(IMPORTANT, again=n)])
                self.write_test("print(1)")
                self.answer(rv)
                self.write_test("assert 1 == 1")
                self.assertEqual(self.answer(rv)[0], 0)

    def test_a_task_from_before_the_count(self):
        self.assertEqual(o.review_given({"_test_review": {"sig": "a", "found": [], "told": True}}), 1)
        self.assertEqual(o.review_given({"_test_review": {"sig": "a", "found": []}, "test_review_retry": True}), 2)
        self.assertEqual(o.review_given({}), 0)

    def test_the_reviewer_knows_the_users_messages(self):
        tips = [{"id": "a", "task": "M1.T1", "text": "Drop knappen"}, {"id": "b", "task": "M1.T1", "text": "Et tip", "by": "planner"}]
        rv = Reviewer([])
        with mock.patch.object(o, "tips_load", return_value=tips):
            self.answer(rv)
        self.assertIn("1. Drop knappen", rv.asked[0])
        self.assertNotIn("Et tip", rv.asked[0])

    def test_sound_test_is_not_reviewed_again_at_the_end(self):
        rv = Reviewer([])
        self.assertEqual(self.answer(rv)[0], 0)
        self.git("add", "-A")
        with mock.patch.object(o, "TEST_REVIEWER", rv):
            self.assertEqual(o.review_test(self.st, self.task, "HEAD"), [])
            self.assertEqual(rv.calls, 1)
            self.write_test("print(2)")
            self.git("add", "-A")
            o.review_test(self.st, self.task, "HEAD")
        self.assertEqual(rv.calls, 2)

    def test_no_review_of_a_failed_test_or_in_a_model_test(self):
        rv = Reviewer([IMPORTANT])
        self.assertEqual(self.answer(rv, ok=False)[0], 1)
        del self.task["base"]
        self.assertEqual(self.answer(rv)[0], 0)
        self.assertEqual(rv.calls, 0)

    def test_documentation_findings_never_send_back(self):
        doc = dict(IMPORTANT, about="documentation")
        self.assertEqual(self.answer(Reviewer([doc]))[0], 0)
        self.assertEqual(self.task["review_notes"], [{**doc, "attempt": 1}])      # but they are noted
        self.assertEqual(o.sends_back([{"severity": "important"}]), [{"severity": "important"}])

    def test_waiting_for_the_review_is_not_the_workers_time(self):
        before, clock = o.review_wait_s(), iter([100.0, 160.0, 160.0])
        with mock.patch.object(o, "review_test", return_value=[]), mock.patch.object(o, "TEST_REVIEWER", Reviewer()), \
                mock.patch.object(o.time, "time", side_effect=lambda: next(clock)):
            o.bridge_test_review(self.st, self.task)
        self.assertAlmostEqual(o.review_wait_s() - before, 60.0)

    def test_a_broken_review_does_not_break_the_test_run(self):
        rv = mock.Mock()
        rv.review.side_effect = RuntimeError("nede")
        self.assertEqual(self.answer(rv), (0, "output"))


class WholeTask(Project):
    def run_task(self, reviewer, worker):
        """execute_task with a worker function(attempt); returns the notes each attempt got."""
        notes = []

        def run(st, task, note=""):
            notes.append(note)
            worker(len(notes), reviewer)
            return "RESULTAT: ok"
        self.task.update(attempts=0, status="pending")
        with mock.patch.object(o, "run_worker", side_effect=run), mock.patch.object(o, "TEST_REVIEWER", reviewer), \
                mock.patch.object(o, "run_test", return_value=(True, "ok")), mock.patch.object(o, "guard_check", return_value=[]), \
                mock.patch.object(o, "is_cloud", return_value=False), mock.patch.object(o, "on_claude", return_value=False):
            o.execute_task(self.st, None, {"tasks": [self.task]}, self.task)
        self.assertEqual(self.task["status"], "done")
        return notes

    def test_fixed_in_the_same_session_is_one_attempt(self):
        def worker(n, rv):
            self.assertEqual(self.answer(rv)[0], 4)
            self.write_test("print('rettet')")
        rv = Reviewer([IMPORTANT], [])
        self.assertEqual(len(self.run_task(rv, worker)), 1)

    def test_changed_but_still_weak_is_not_sent_back_again(self):
        def worker(n, rv):
            self.answer(rv)
            self.write_test("print('stadig svag')")
        self.assertEqual(len(self.run_task(Reviewer([IMPORTANT], [IMPORTANT]), worker)), 1)

    def test_a_new_problem_found_in_the_second_round_does_not_send_back(self):
        def worker(n, rv):
            self.answer(rv)
            self.write_test("print('rettet')")
            self.answer(rv)
        self.assertEqual(len(self.run_task(Reviewer([IMPORTANT], [dict(IMPORTANT, problem="nyt")]), worker)), 1)

    def test_not_solved_at_the_end_gives_one_new_attempt(self):
        def worker(n, rv):
            self.answer(rv)
            self.write_test(f"print('stadig svag {n}')")
        still = [dict(IMPORTANT, again=1)]
        notes = self.run_task(Reviewer([IMPORTANT], still, still, still), worker)
        self.assertEqual(len(notes), 2)
        self.assertIn("stadig ikke løst", notes[1])

    def test_ignored_findings_give_one_new_attempt(self):
        def worker(n, rv):
            self.answer(rv)
        notes = self.run_task(Reviewer([IMPORTANT]), worker)
        self.assertEqual(len(notes), 2)
        self.assertIn("kan ikke fejle", notes[1])

    def test_worker_without_the_bridge_is_sent_back_once(self):
        def worker(n, rv):
            self.write_test(f"print({n + 10})")
        self.assertEqual(len(self.run_task(Reviewer([IMPORTANT], [IMPORTANT]), worker)), 2)

    def test_without_the_bridge_what_is_not_solved_is_sent_back_once_more(self):
        def worker(n, rv):
            self.write_test(f"print({n + 10})")
        still = [dict(IMPORTANT, again=1)]
        self.assertEqual(len(self.run_task(Reviewer([IMPORTANT], still, still, still), worker)), 3)


class ChooseReviewer(unittest.TestCase):
    def start(self, who, cloud=True, reviewer="ds", key="k", **env):
        env = {"ORCH_TEST_REVIEWER": who, **env}
        cfg = {"key": key, "base_url": "u", "max_tokens": 1}
        with mock.patch.dict(os.environ, env), mock.patch.object(o, "REVIEWER", reviewer), mock.patch.object(o, "say"), \
                mock.patch.object(o, "cloud_config", return_value=cfg), mock.patch.object(o, "TEST_REVIEWER", None), \
                mock.patch.object(o, "REVIEW_TESTS", True):
            o.start_test_reviewer(cloud)
            return o.TEST_REVIEWER

    def test_choices(self):
        self.assertEqual(self.start(""), "ds")
        self.assertEqual(self.start("deepseek"), "ds")
        r = self.start("nvidia", ORCH_TEST_REVIEW_NVIDIA_MODEL="a/b")
        self.assertEqual((type(r), r.model), (o.NvidiaReviewer, "a/b"))
        r = self.start("local", cloud=False, reviewer=None, ORCH_TEST_REVIEW_LOCAL_MODEL="qwen:x")
        self.assertEqual((type(r), r.model), (o.LocalReviewer, "qwen:x"))

    def test_claude_reviews_on_the_subscription(self):
        r = self.start("claude", ORCH_TEST_REVIEW_CLAUDE_MODEL="")
        self.assertEqual((type(r), r.model), (o.ClaudeReviewer, "sonnet"))
        self.assertEqual(self.start("claude", ORCH_TEST_REVIEW_CLAUDE_MODEL="opus").model, "opus")
        logged = []
        def cli(system, user, schema, on_result=None, **kw):
            on_result({"usage": {"input_tokens": 5, "cache_read_input_tokens": 100, "output_tokens": 7}})
            return {"summary": "s", "findings": [IMPORTANT]}
        with mock.patch.object(o, "claude_cli_call", side_effect=cli) as call, mock.patch.object(o, "ledger", logged.append), \
                mock.patch.object(o, "say"):
            self.assertEqual(len(r.review(None, "x", "s", "u", o.TEST_FINDINGS_SCHEMA)["findings"]), 1)
        self.assertEqual(call.call_args.kwargs["model"], "sonnet")
        self.assertEqual([(e["model"], e["in"], e["out"], e["usd"]) for e in logged], [("sonnet", 105, 7, 0)])

    def test_claude_at_its_limit_falls_back_to_deepseek(self):
        r, ds = self.start("claude"), Reviewer([IMPORTANT])
        with mock.patch.object(o, "claude_cli_call", side_effect=RuntimeError("limit")), mock.patch.object(o, "REVIEWER", ds), \
                mock.patch.object(o, "say"):
            self.assertEqual(len(r.review(None, "x", "s", "u", o.TEST_FINDINGS_SCHEMA)["findings"]), 1)

    def test_code_stays_home_without_cloud(self):
        self.assertIsNone(self.start("nvidia", cloud=False))
        self.assertIsNone(self.start("claude", cloud=False))

    def test_nvidia_without_a_key_uses_deepseek(self):
        self.assertEqual(self.start("nvidia", key=""), "ds")

    def test_nvidia_down_falls_back(self):
        r, ds = self.start("nvidia"), Reviewer([IMPORTANT])
        with mock.patch.object(r, "call", side_effect=RuntimeError("504")), mock.patch.object(o, "REVIEWER", ds), \
                mock.patch.object(o, "say"):
            self.assertEqual(len(r.review(None, "x", "s", "u", o.TEST_FINDINGS_SCHEMA)["findings"]), 1)
        with mock.patch.object(r, "call", side_effect=RuntimeError("504")), mock.patch.object(o, "REVIEWER", None), \
                mock.patch.object(o, "say"):
            self.assertIsNone(r.review(None, "x", "s", "u", o.TEST_FINDINGS_SCHEMA))

    def test_local_uses_the_workers_loaded_model_as_it_is(self):
        with mock.patch.object(o, "WORKER", "dsh"), mock.patch.object(o, "worker_model_name", return_value="qwen:x"):
            same, other = self.start("local", ORCH_TEST_REVIEW_LOCAL_MODEL="qwen:x"), self.start("local", ORCH_TEST_REVIEW_LOCAL_MODEL="y")
        sent = []
        reply = {"message": {"content": json.dumps({"summary": "s", "findings": []})}}
        with mock.patch.object(o, "ollama_chat", side_effect=lambda b, t: sent.append(b) or reply), mock.patch.object(o, "say"):
            for r in (same, other):
                self.assertEqual(r.review(None, "x", "s", "u" * 200_000, o.TEST_FINDINGS_SCHEMA)["findings"], [])
        self.assertEqual([b["model"] for b in sent], ["qwen:x", "y"])
        self.assertEqual([b.get("options") for b in sent], [{"num_predict": 16000}, {"num_ctx": 65536, "num_predict": 16000}])
        self.assertLess(len(sent[0]["messages"][1]["content"]), 151_000)

    def test_the_page_can_save_the_choice(self):
        s, err = webview.clean_settings({"test_reviewer": "nvidia", "test_review_nvidia_model": "z-ai/glm-5.3-flash",
                                         "test_review_local_model": "qwen4-35b-64k:latest"})
        self.assertIsNone(err)
        self.assertEqual(s["test_reviewer"], "nvidia")
        self.assertTrue(all(k in o.SETTINGS_ENV for k in s))
        self.assertIsNotNone(webview.clean_settings({"test_reviewer": "gpt"})[1])
        s, err = webview.clean_settings({"test_reviewer": "claude", "test_review_claude_model": "opus"})
        self.assertEqual((err, s), (None, {"test_reviewer": "claude", "test_review_claude_model": "opus"}))
        self.assertTrue(all(k in o.SETTINGS_ENV for k in s))


class TestRuns(Project):
    def run_cmd(self, cmd):
        return o.exec_test(self.st, dict(self.task, test=cmd), "test")

    def test_keys_are_not_in_the_tests_environment(self):
        show = "python -c \"import os; print(os.environ.get('DEEPSEEK_API_KEY'), os.environ.get('PATH') is not None)\""
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "sk-dummy", "ANTHROPIC_API_KEY": "dummy"}):
            self.assertIn("None True", self.run_cmd(show)[1])
            with mock.patch.dict(os.environ, {"ORCH_TEST_KEYS": "deepseek_api_key, ANTHROPIC_API_KEY"}):
                self.assertIn("sk-dummy True", self.run_cmd(show)[1])
                self.assertNotIn("ANTHROPIC_API_KEY", o.claude_cli_env())   # Claude must stay on the subscription

    def test_commands_that_only_answer(self):
        self.assertFalse(self.run_cmd("Test-Path mangler.txt")[0])
        self.assertTrue(self.run_cmd("Test-Path .gitignore")[0])
        self.assertFalse(self.run_cmd("Select-String -Path .gitignore -Pattern findesikke")[0])
        self.assertTrue(self.run_cmd("Select-String -Path .gitignore -Pattern orch")[0])

    def test_attempt_numbers_go_on_after_an_answer(self):
        """The logs are named after the attempt, so a new round must not start at 1 again."""
        seen = []
        answers = iter(["prøv med X", "s"])
        rv = {"action": "ask_user", "reason": "r", "note_to_worker": "", "new_tasks": []}
        self.task.update(attempts=0, status="pending")
        with mock.patch.object(o, "run_worker", side_effect=lambda st, t, note="": seen.append((t["attempts"], o.tries(t))) or "x"), \
                mock.patch.object(o, "run_test", return_value=(False, "nej")), mock.patch.object(o, "review_failure", return_value=rv), \
                mock.patch.object(o, "planner_advice", return_value=None), mock.patch.object(o, "ask", side_effect=lambda *a, **k: next(answers)), \
                mock.patch.object(o, "is_cloud", return_value=False), mock.patch.object(o, "CLOUD", False), \
                mock.patch.object(o, "on_claude", return_value=False):
            o.execute_task(self.st, None, {"tasks": [self.task]}, self.task)
        self.assertEqual(seen, [(1, 1), (2, 2), (3, 1)])

    def test_budget_push_can_be_turned_off(self):
        (self.st.dir / "push.json").write_text(json.dumps({"on": True, "events": {"budget": False}}), encoding="utf-8")
        with mock.patch.object(o, "SPENT_FILE", self.st.logs / "cloud-spent.json"):
            self.assertFalse(o.push_prefs()["events"]["budget"])


if __name__ == "__main__":
    unittest.main()
