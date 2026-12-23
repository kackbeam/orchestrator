"""OpenCode's free models as worker, with the normal worker behind them.

No OpenCode call and no network: the events are the ones `opencode run --format json` wrote in December 2026.
Run: python -m unittest tests.test_opencode_worker
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import bench  # noqa: E402
import opencode_worker as oc  # noqa: E402
import orchestrator as o  # noqa: E402
import reverse  # noqa: E402
import webview  # noqa: E402

MODEL = "hy4-flash-free"
START = {"type": "step_start", "sessionID": "ses_1", "part": {"type": "step-start"}}
TOOL = {"type": "tool_use", "part": {"tool": "shell", "state": {"status": "completed", "input": {"command": "python t.py"}, "output": "ok"}}}
DENIED = {"type": "tool_use", "part": {"tool": "shell", "state": {"status": "error", "input": {"command": "git push"}, "error": "Permission denied: shell"}}}
TEXT = {"type": "text", "part": {"text": "RESULTAT: færdig"}}
FINISH = {"type": "step_finish", "part": {"tokens": {"input": 300, "output": 50, "reasoning": 7, "cache": {"read": 9000, "write": 0}}}}
ERROR = {"type": "error", "error": {"type": "provider.no-route", "message": "Model unavailable: opencode/x"}}


def retry(seconds):
    return {"type": "retry", "attempt": 2, "nextRetryAt": (time.time() + seconds) * 1000,
            "error": {"type": "provider.rate-limit", "message": "Free usage exceeded"}}


def lines(*events):
    return [json.dumps(e) + "\n" for e in events]


class Events(unittest.TestCase):
    def follow(self, *events):
        f, final = oc.Follower(), {"ctx_max": 200000}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(o, "say") as say:
            o.follow_events(f.translate(lines(*events)), os.path.join(d, "e.jsonl"), final)
        return f, final, [c[0][0] for c in say.call_args_list]

    def test_a_good_run_reads_like_a_dsh_run(self):
        f, final, said = self.follow(START, TOOL, FINISH, START, TEXT, FINISH)
        self.assertEqual((final["answer"], final["steps"], f.down, f.session), ("RESULTAT: færdig", 2, None, "ses_1"))
        self.assertEqual((final["tok_in"], final["tok_cache"], final["tok_out"]), (600, 18000, 114))
        self.assertTrue(any("▸ shell: python t.py" in s for s in said))

    def test_a_refused_command_is_a_tool_error_and_not_a_dead_model(self):
        f, _, said = self.follow(START, DENIED, FINISH)
        self.assertIsNone(f.down)
        self.assertTrue(any("Permission denied" in s for s in said))

    def test_an_error_means_the_model_is_down(self):
        f, final, _ = self.follow(ERROR)
        self.assertIn("Model unavailable", f.down)
        self.assertIn("Model unavailable", final["error"])

    def test_short_waits_are_left_to_opencode_and_long_ones_are_a_limit(self):
        short, _, _ = self.follow(retry(oc.RETRY_WAIT_MAX_S - 60))
        self.assertIsNone(short.stalled())
        limit, _, _ = self.follow(retry(7200))
        self.assertIn("Free usage exceeded", limit.stalled())
        self.assertAlmostEqual(limit.until, time.time() + 7200, delta=30)

    def test_the_free_limit_tells_when_it_opens(self):
        # as OpenCode wrote it on 23 December 2026
        f, _, _ = self.follow({"type": "error", "error": {"type": "provider.free-limit", "message": "Free usage limit reached.", "status": 429,
                                                          "retryAfterMs": 4011000}})
        self.assertIn("Free usage limit", f.down)
        self.assertAlmostEqual(f.until, time.time() + 4011, delta=30)

    def test_silence_stops_the_attempt_later_inside_a_step(self):
        for in_step, minutes in ((False, oc.SILENT_MIN), (True, oc.SILENT_STEP_MIN)):
            f = oc.Follower()
            f.in_step = in_step
            self.assertIsNone(f.stalled(f.last + (minutes - 1) * 60))
            self.assertIn("intet svar", f.stalled(f.last + (minutes + 1) * 60))

    def test_broken_lines_are_skipped(self):
        self.assertEqual(list(oc.Follower().translate(["not json\n", "[]\n", '{"type":"text"}\n', "\n"]))[0][:15], '{"type": "text"')


class Setup(unittest.TestCase):
    def test_only_free_models_can_be_used(self):
        for m in o.opencode_worker.OPENCODE_MODELS:
            self.assertTrue(m.endswith("-free") or m == "big-pickle", m)
        with mock.patch.dict(os.environ, {"ORCH_OPENCODE_MODEL": "gpt-6.1-sol"}):
            self.assertEqual(oc.model(), oc.OPENCODE_DEFAULT)
        with mock.patch.dict(os.environ, {"ORCH_OPENCODE_MODEL": MODEL}):
            self.assertEqual(oc.model(), MODEL)
        self.assertIsNotNone(webview.clean_settings({"opencode_model": "gpt-6.1-sol"})[1])
        s = {"worker": "opencode", "opencode_model": MODEL}
        self.assertEqual(webview.clean_settings(s), (s, None))

    def test_permissions_and_command(self):
        c = json.loads(oc.config(".", craft=True))
        self.assertEqual(c["permission"]["external_directory"], "deny")
        self.assertEqual(c["permission"]["shell"]["git commit*"], "deny")
        self.assertEqual(list(c["permission"]["shell"])[0], "*")   # the last matching rule wins
        self.assertIn("craft", c["mcp"])
        self.assertNotIn("mcp", json.loads(oc.config(".")))
        cmd = oc.command("oc.exe", MODEL, "P M1.T1")
        self.assertIn("--standalone", cmd)
        self.assertEqual(cmd[-1], "opencode/" + MODEL)

    def test_missing_program_leaves_the_normal_worker(self):
        with mock.patch.object(o, "OPENCODE", ""), mock.patch.object(oc, "find_cli", return_value=None), mock.patch.object(o, "say"):
            o.opencode_start()
            self.assertEqual(o.OPENCODE, "")

    def test_reverse_engineering_choice(self):
        s = reverse.worker_settings("opencode:" + MODEL)
        self.assertEqual((s["worker"], s["opencode_model"], s["cloud"]), ("opencode", MODEL, "only"))
        self.assertIsNone(webview.clean_settings(s)[1])
        with self.assertRaises(reverse.Problem):
            reverse.worker_settings("opencode:gpt-6.1-sol")


class WhoWorks(unittest.TestCase):
    def setUp(self):
        for k, v in {"OPENCODE": MODEL, "WORKER": "dsh", "CLOUD": True, "CLOUD_ONLY": True, "OPENCODE_DOWN_UNTIL": 0,
                     "CLOUD_MODEL": "deepseek-flash", "over_budget": lambda: False, "say": mock.Mock(), "notify": mock.Mock()}.items():
            p = mock.patch.object(o, k, v)
            p.start()
            self.addCleanup(p.stop)

    def test_opencode_first_then_the_normal_worker(self):
        t = {"id": "M1.T1", "attempts": 1, "worker": "cloud"}
        self.assertTrue(o.on_opencode(t))
        self.assertFalse(o.is_cloud(t))
        o.opencode_fallback(t, "limit")
        self.assertFalse(o.on_opencode(t))
        self.assertTrue(o.is_cloud(t))
        with mock.patch.object(o.time, "time", return_value=time.time() + oc.DOWN_MIN * 60 + 5):
            o.opencode_reopen()
        self.assertTrue(o.on_opencode(t))

    def test_the_wait_has_a_floor_and_a_ceiling(self):
        now = time.time()
        for until, want in ((None, 3600), (now + 7200, 7200), (now + 10**7, 86400), (now - 50, 3600)):
            o.opencode_fallback({"id": "M1.T1"}, "x", until)
            self.assertAlmostEqual(o.OPENCODE_DOWN_UNTIL, now + want, delta=30)

    def test_an_escalated_task_stays_with_the_cloud(self):
        self.assertFalse(o.on_opencode({"attempts": 1, "escalated": True}))

    def execute(self, run, tests):
        task = {"id": "M1.T1", "title": "t"}
        with mock.patch.object(o, "run_worker", run), mock.patch.object(o, "task_base", return_value="b"), \
             mock.patch.object(o, "has_changes", return_value=True), mock.patch.object(o, "run_test", side_effect=tests), \
             mock.patch.object(o, "git", return_value=""), mock.patch.object(o, "foreign_commits_note", return_value="b"), \
             mock.patch.object(o, "guard_check", return_value=None), mock.patch.object(o, "review_test", return_value=None), \
             mock.patch.object(o, "check_reload"), mock.patch.object(o, "check_long_task"), mock.patch.object(o, "exec_test", return_value=(True, "")), \
             mock.patch.object(o, "review_test_failure", return_value=""), mock.patch.object(o, "OPENCODE_DOWN", None):
            o.execute_task(mock.Mock(proj=Path(".")), None, None, task)
        return task

    def test_a_dead_model_is_not_an_attempt(self):
        seen = []

        def run(st, task, note):
            seen.append((o.on_opencode(task), task["attempts"], note))
            o.OPENCODE_DOWN = ("limit", None) if o.on_opencode(task) else None
            return "RESULTAT: ok"
        task = self.execute(run, [(True, "")])
        self.assertEqual([s[:2] for s in seen], [(True, 1), (False, 1)])
        self.assertIn("fortsæt derfra", seen[1][2])
        self.assertEqual((task["status"], task["attempts"]), ("done", 1))
        self.assertEqual([(r["opencode"], r["cloud"]) for r in task["runs"]], [(MODEL, False), ("", True)])

    def test_two_failed_tests_move_the_task_to_the_cloud(self):
        who = []

        def run(st, task, note):
            who.append(o.on_opencode(task))
            return "RESULTAT: Service Unavailable"   # a word in the answer is not a dead model
        task = self.execute(run, [(False, "x"), (False, "x"), (True, "")])
        self.assertEqual(who, [True, True, False])
        self.assertTrue(task["escalated"])


class OneAttempt(unittest.TestCase):
    """run_worker with a small program in OpenCode's place."""
    def attempt(self, *events, code=0):
        with tempfile.TemporaryDirectory() as d:
            proj = Path(d)
            subprocess.run(["git", "init", "-q", d], check=True)
            (proj / "out.jsonl").write_text("".join(lines(*events)), encoding="utf-8")
            prog = ("import os,sys,pathlib; pathlib.Path('got.txt').write_bytes(sys.stdin.buffer.read()); "
                    "pathlib.Path('env.txt').write_text(str('DEEPSEEK_API_KEY' in os.environ) + os.environ['OPENCODE_CONFIG_CONTENT']); "
                    f"sys.stdout.buffer.write(open('out.jsonl','rb').read()); sys.exit({code})")
            st = o.State(proj)
            st.data = {"goal": "g", "milestones": []}
            task = {"id": "M1.T1", "title": "t", "prompt": "Lav æøå", "files": ["a.py"], "done_when": "d", "test": "python t.py", "attempts": 1}
            with mock.patch.object(o, "OPENCODE", MODEL), mock.patch.object(o, "WORKER", "dsh"), mock.patch.object(o, "say"), \
                 mock.patch.object(o, "notify"), mock.patch.object(o, "OPENCODE_DOWN", None), mock.patch.object(o, "TIPS_FILE", None), \
                 mock.patch.object(oc, "command", return_value=[sys.executable, "-c", prog]), \
                 mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "sk-x"}), mock.patch.object(o, "load_user_env"):
                result = o.run_worker(st, task)
                down = o.OPENCODE_DOWN
            return result, down, (proj / "got.txt").read_text(encoding="utf-8"), (proj / "env.txt").read_text()

    def test_prompt_answer_and_environment(self):
        result, down, prompt, env = self.attempt(START, TOOL, TEXT, FINISH)
        self.assertEqual((result.strip(), down), ("RESULTAT: færdig", None))
        self.assertIn("Lav æøå", prompt)
        self.assertIn("OpenCode som worker", prompt)
        self.assertTrue(env.startswith("False"))   # the worker does not get our API keys
        self.assertIn("git commit*", env)

    def test_error_and_silence_are_reported(self):
        self.assertIn("Model unavailable", self.attempt(ERROR, code=1)[1][0])
        self.assertIn("uden svar", self.attempt(code=1)[1][0])


class ModelTest(unittest.TestCase):
    """The free models in the model test (bench.py)."""
    CASE = {"id": "W9", "title": "Prøve", "level": "let", "suite": "v2", "seed": {"a.py": "x = 1\n"}, "hidden": "print('HIDDEN 2/2')",
            "task": {"title": "Ret a", "prompt": "Ret a.py", "files": ["a.py"], "test": "python a.py"}}

    def bench(self, down=None):
        """One test run with two tasks, where the worker and the visible test are played. -> (entries, worker calls)"""
        run = oc.Follower()
        run.tokens, run.timed_tokens, run.timed_secs = 500, 300, 6.0
        calls = []

        def worker(st, task, note):
            calls.append((o.on_opencode(task), o.OPENCODE))
            return "svar"

        gpu = mock.Mock()
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d, \
                mock.patch.multiple(bench, o=o, BENCH=Path(d), RESULTS=Path(d) / "results.jsonl", STATUS=Path(d) / "status.json",
                                    CLOUD_RUN=False, OC_RUN=False, wait_for_gpu=gpu, say=lambda s: None,
                                    quality_judge=lambda task, diff: {"total": 80, "comment": "", "scores": {}}), \
                mock.patch.multiple(o, WORKER="dsh", OPENCODE="", OPENCODE_DOWN=down, OPENCODE_DOWN_UNTIL=0, OPENCODE_RUN=run, CURRENT_TASK=None,
                                    run_worker=worker, run_test=lambda st, task: (True, "ok"), guard_check=lambda *a: [], say=lambda *a, **k: None):
            (Path(d) / "runs").mkdir()
            bench.run_worker_bench(mock.Mock(kind="opencode", model=MODEL), [self.CASE, dict(self.CASE, id="W10")], "r1")
            rows = [json.loads(x) for x in (Path(d) / "results.jsonl").read_text(encoding="utf-8").splitlines()]
        gpu.assert_not_called()   # a free cloud model does not wait for the graphics card
        return rows, calls

    def test_a_result_is_scored_like_the_other_models(self):
        rows, calls = self.bench()
        self.assertEqual(calls, [(True, MODEL)] * 2)
        e = rows[0]
        self.assertEqual((e["kind"], e["model"], e["passed"], e["hidden"], e["tokens"], e["tps"], e["tps_wait"]),
                         ("opencode", MODEL, 1, "2/2", 500, 50.0, True))
        self.assertGreater(e["score"], 80)
        self.assertNotIn("down", e)

    def test_a_refusal_is_not_a_score_and_ends_the_run(self):
        rows, calls = self.bench(down=("Free usage exceeded", None))
        self.assertEqual((len(rows), len(calls)), (1, 1))
        self.assertEqual((rows[0]["down"], rows[0]["down_reason"]), (True, "Free usage exceeded"))
        self.assertNotIn("passed", rows[0])

    def test_speed_leaves_out_startup_tools_and_retries(self):
        f = oc.Follower()
        at = lambda ev, ms: dict(ev, timestamp=ms)
        tool = {"type": "tool_use", "part": dict(TOOL["part"], time={"start": 11000, "end": 14000})}
        for ev in (at(FINISH, 10000), tool, at(FINISH, 15000), retry(5), at(FINISH, 99000), at(FINISH, 100000)):
            f.convert(ev)
        self.assertEqual((f.tokens, f.timed_tokens, f.timed_secs), (57 * 4, 57 * 2, 3.0))

    def test_only_free_models_and_only_as_worker(self):
        with mock.patch.object(webview, "BENCH_DIR", Path("findes-ikke")), mock.patch.object(webview.subprocess, "Popen") as popen:
            start = lambda typ, model: webview.bench_start({"type": typ, "kind": "opencode", "model": model})[0]
            self.assertEqual((start("worker", "gpt-5"), start("planner", MODEL)), (400, 400))
            with mock.patch.object(oc, "find_cli", lambda: None):
                self.assertEqual(start("worker", MODEL), 503)
        popen.assert_not_called()


class Page(unittest.TestCase):
    def test_task_shows_opencode(self):
        t = {"worker": "cloud", "status": "done", "runs": [{"cloud": False, "claude": "", "opencode": MODEL}]}
        self.assertEqual(webview.ran_where(t), {"cloud": False, "claude": "", "opencode": MODEL})

    def test_statistics_name_the_model(self):
        log = ("===== 2026-12-23 10:00:00 orchestrator startet =====\n[10:00:00] Worker: opencode\n"
               f"[10:00:01] ▶ M1.T1 Titel (forsøg 1) 🛠 opencode · {MODEL}\n[10:00:30]     worker brugte 7 trin, største kontekst 9k af 1024k (1%)\n"
               "[10:00:40] ✔ M1.T1 bestået og committet\n")
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "orchestrator.log"
            f.write_text(log, encoding="utf-8")
            a = webview._parse_attempts(f, [], "")
        self.assertEqual([(x["model"], x["steps"], x["end"], x["cloud"]) for x in a], [(MODEL, 7, "ok", False)])


if __name__ == "__main__":
    unittest.main()
