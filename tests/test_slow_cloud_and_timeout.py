"""A cloud model that is too slow, a worker stopped by the time limit, and the notes a split leaves behind."""
import json, os, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import orchestrator as o

STRATA = "strata-qwen4-35b-128k"
REPORT = "findings/story.json"


def live(waits=(), phase=None, active=False, last=0.0):
    return SimpleNamespace(waits=list(waits), phase=phase, active=active, last_token=last, pop_events=lambda: [], status=lambda: "",
                           close=lambda: None)


class Base(unittest.TestCase):
    """Cloud only on NVIDIA, no pool, nothing local installed; each test changes what it needs."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.said, self.pushed = [], []
        self.env({"ORCH_CLOUD_POOL": "", "ORCH_NO_FALLBACK": "", "ORCH_DSH_MODEL": "qwen4-35b-128k:latest",
                  "ORCH_WORKER_TIMEOUT_MIN": "30"})
        self.set(say=lambda *a, **k: self.said.append(" ".join(map(str, a))), notify=lambda *a, **k: self.pushed.append(a[0]),
                 WORKER="dsh", CLOUD=True, CLOUD_ONLY=True, CLOUD_ACTIVE=True, CLOUD_PROVIDER="nvidia", CLOUD_LABEL="NVIDIA",
                 CLOUD_MODEL="nv/a", CLOUD_FELL_BACK=False, CLOUD_HEALTH={}, CLOUD_SLOW_UNTIL=0, LOCAL_STANDIN=set(),
                 LOCAL_STANDIN_OK=True, LIVE=None, LIVE_PATCH=None, SLOW_WAIT_S=60.0, over_budget=lambda: False,
                 cloud_config=lambda *a: {"key": "x"}, start_live=mock.Mock(), CURRENT_TASK=None, check_long_task=lambda: None)
        self.strata(installed=[])

    def env(self, values):
        p = mock.patch.dict(os.environ, values)
        p.start()
        self.addCleanup(p.stop)

    def set(self, **values):
        for k, v in values.items():
            p = mock.patch.object(o, k, v)
            p.start()
            self.addCleanup(p.stop)

    def strata(self, installed, start=None):
        for k, v in (("installed", lambda: installed), ("start", mock.Mock(return_value=start))):
            p = mock.patch.object(o.strata_server, k, v)
            p.start()
            self.addCleanup(p.stop)

    def log(self):
        return "\n".join(self.said)


class Slow(Base):
    def test_only_slow_when_the_latest_calls_all_waited(self):
        for waits, slow in (([85] * 4, True), ([1, 1, 85, 85, 85, 85], True), ([60] * 4, True), ([85] * 3, False),
                            ([85, 85, 85, 59], False), ([85, 85, 85, 85, 2], False), ([], False)):
            with self.subTest(waits=waits), mock.patch.object(o, "LIVE", live(waits)):
                self.assertEqual(bool(o.slow_cloud()), slow)

    def test_a_local_worker_is_never_too_slow(self):
        self.set(LIVE=live([85] * 4), CLOUD_ACTIVE=False)
        self.assertEqual(o.slow_cloud(), "")

    def test_zero_turns_it_off(self):
        self.set(LIVE=live([85] * 4), SLOW_WAIT_S=0)
        self.assertEqual(o.slow_cloud(), "")

    def test_local_strata_before_paid_deepseek(self):
        self.assertEqual(o.slow_standin(), "deepseek")
        self.strata(installed=[STRATA])
        self.assertEqual(o.slow_standin(), "local")

    def test_free_pool_model_first_and_a_paid_one_after_strata(self):
        pool = '[{"provider":"nvidia","model":"nv/a"},{"provider":"%s","model":"%s"}]'
        with mock.patch.dict(os.environ, {"ORCH_CLOUD_POOL": pool % ("deepseek", "deepseek-flash")}):
            self.assertEqual(o.slow_standin(), "pool")
            self.strata(installed=[STRATA])
            self.assertEqual(o.slow_standin(), "local")
        with mock.patch.dict(os.environ, {"ORCH_CLOUD_POOL": pool % ("nvidia", "nv/b")}):
            self.assertEqual(o.slow_standin(), "pool")

    def test_no_paid_model_when_the_budget_is_used_or_the_fallback_is_off(self):
        with mock.patch.object(o, "over_budget", lambda: True):
            self.assertEqual(o.slow_standin(), "")
        self.strata(installed=[STRATA])
        with mock.patch.dict(os.environ, {"ORCH_NO_FALLBACK": "1"}):
            self.assertEqual(o.slow_standin(), "")

    def test_moving_to_strata(self):
        self.strata(installed=[STRATA])
        o.leave_slow_cloud(None, {"id": "M1.T1"}, "85 s")
        self.assertEqual(os.environ["ORCH_DSH_MODEL"], STRATA)
        self.assertFalse(o.is_cloud({"id": "M1.T1"}))
        self.assertTrue(o.is_cloud({"id": "M1.T2"}))
        self.assertGreater(o.CLOUD_SLOW_UNTIL, time.time())
        o.start_live.assert_called_once_with(None, standin=True)

    def test_the_users_own_local_model_is_kept_when_the_cloud_is_only_for_hard_tasks(self):
        self.set(CLOUD_ONLY=False)
        self.strata(installed=[STRATA])
        o.leave_slow_cloud(None, {"id": "M1.T1"}, "85 s")
        self.assertEqual(os.environ["ORCH_DSH_MODEL"], "qwen4-35b-128k:latest")
        o.start_live.assert_not_called()

    def test_strata_that_cannot_start_gives_the_task_to_deepseek(self):
        self.strata(installed=[STRATA], start="Strata er i brug")
        with mock.patch.object(o, "cloud_fallback") as fallback:
            o.leave_slow_cloud(None, {"id": "M1.T1"}, "85 s")
        fallback.assert_called_once()
        self.assertTrue(o.is_cloud({"id": "M1.T1"}))
        self.assertIn("Strata er i brug", self.log())


class Drive(Base):
    """_drive_worker with a clock that jumps one minute per look."""

    def drive(self, lv, minutes, final=None):
        clock = [1000.0]
        proc = mock.Mock(pid=1, stdin=mock.Mock(), stdout=iter(()))
        proc.poll.side_effect = lambda: None if (clock[0] - 1000) / 60 < minutes and not self.killed else 0
        self.killed = []
        final = {} if final is None else final
        fake = SimpleNamespace(time=lambda: clock[0], sleep=lambda s: clock.__setitem__(0, clock[0] + 60))
        if lv.last_token:
            type(lv).last_token = property(lambda s: clock[0], lambda s, v: None)
        with mock.patch.object(o, "time", fake), mock.patch.object(o.subprocess, "Popen", return_value=proc), \
                mock.patch.object(o, "kill_tree", self.killed.append), mock.patch.object(o, "LIVE", lv), \
                mock.patch.object(o, "review_wait_s", lambda: 0):
            o._drive_worker(["x"], "p", False, final, lambda ext: self.root / f"a{ext}", SimpleNamespace(proj=self.root))
        self.minutes = (clock[0] - 1000) / 60
        return final

    def writing(self, phase):
        class Live(SimpleNamespace):
            pass
        return Live(**{**vars(live([5], phase, True)), "last_token": 1.0})

    def test_time_limit_stops_a_thinking_worker_at_once(self):
        final = self.drive(self.writing("thinking"), 100)
        self.assertEqual((final["timed_out"], self.minutes), (31, 31))
        self.assertNotIn("grace", final)
        self.assertEqual(final["waits"], (1, 5))

    def test_a_writing_worker_gets_one_extension(self):
        final = self.drive(self.writing("tool"), 100)
        self.assertEqual((final["grace"], final["timed_out"]), (10, 41))
        self.assertEqual(self.killed, [1])

    def test_a_worker_that_finishes_in_the_extension_is_not_stopped(self):
        final = self.drive(self.writing("content"), 35)
        self.assertEqual(self.killed, [])
        self.assertNotIn("timed_out", final)

    def test_slow_model_is_left_when_there_is_another(self):
        self.strata(installed=[STRATA])
        final = self.drive(live([85] * 4), 100)
        self.assertEqual((final["slow_cloud"], self.killed, self.minutes), ("85 s ventetid pr. modelkald", [1], 1))

    def test_slow_model_is_kept_and_reported_once_when_there_is_no_other(self):
        self.env({"ORCH_NO_FALLBACK": "1"})
        final = self.drive(live([85] * 4), 10)
        self.assertNotIn("slow_cloud", final)
        self.assertEqual((self.killed, len(self.pushed)), ([], 1))

    def test_a_model_that_stops_twice_is_left(self):
        self.strata(installed=[STRATA])
        lv = live([1])
        lv.stalls = 1
        self.assertNotIn("slow_cloud", self.drive(lv, 5))
        lv.stalls = 2
        final = self.drive(lv, 100)
        self.assertEqual((final["slow_cloud"], self.killed), ("gik i stå 2 gange i træk uden nyt i 5 min", [1]))
        with mock.patch.object(o, "CLOUD_ACTIVE", False), mock.patch.object(o, "LIVE", lv):
            self.assertEqual(o.stalled_cloud(), "")

    def test_a_model_that_stops_is_reported_once_when_there_is_no_other(self):
        self.env({"ORCH_NO_FALLBACK": "1"})
        lv = live([1])
        lv.stalls = 2
        self.assertNotIn("slow_cloud", self.drive(lv, 10))
        self.assertEqual((self.killed, len(self.pushed)), ([], 1))

    def test_a_task_is_not_moved_for_ever(self):
        self.strata(installed=[STRATA])
        self.assertNotIn("slow_cloud", self.drive(live([85] * 4), 10, {"slow_moves": o.SLOW_MAX}))


class Texts(Base):
    def test_the_planner_gets_the_figures(self):
        t = o.timeout_text({"timed_out": 30, "waits": (14, 1190), "ctx_peak": 34, "ctx_max": 256, "grace": 10})
        for part in ("tidsgrænsen efter 30 min", "14 modelkald", "20 min", "85 s pr. kald", "13%", "10 min ekstra"):
            self.assertIn(part, t)
        self.assertIsNone(o.INFRA_RE.search(t))     # a real attempt, not a model service that is down

    def test_without_figures(self):
        self.assertIn("30 min", o.timeout_text({"timed_out": 30}))


class Project(Base):
    def setUp(self):
        super().setUp()
        for a in (["init", "-q"], ["config", "user.email", "t@example.invalid"], ["config", "user.name", "t"]):
            self.git(*a)
        self.write(".gitignore", ".orch/\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "start")
        logs = self.root / ".orch" / "logs"
        logs.mkdir(parents=True)
        self.st = SimpleNamespace(proj=self.root, dir=logs.parent, logs=logs, data={"goal": "g", "milestones": []}, save=lambda: None)
        self.task = {"id": "M1.T1", "title": "t", "prompt": "p", "done_when": "d", "test": "x", "files": [REPORT, "findings/story.md"],
                     "status": "pending"}

    def git(self, *a):
        return subprocess.run(["git", "-C", str(self.root), *a], capture_output=True, text=True, encoding="utf-8", check=True).stdout.strip()

    def write(self, name, text="x\n"):
        (self.root / name).parent.mkdir(parents=True, exist_ok=True)
        (self.root / name).write_text(text, encoding="utf-8")

    def execute(self, worker, test=(False, "nej"), review=None):
        m = {"tasks": [self.task]}
        with mock.patch.object(o, "run_worker", side_effect=worker), mock.patch.object(o, "run_test", return_value=test), \
                mock.patch.object(o, "review_failure", return_value=review), mock.patch.object(o, "review_test", return_value=[]), \
                mock.patch.object(o, "guard_check", return_value=[]), mock.patch.object(o, "review_test_failure", return_value=""):
            o.execute_task(self.st, None, m, self.task)
        return m

    def test_a_slow_model_does_not_cost_an_attempt(self):
        self.strata(installed=[STRATA])
        seen = []

        def worker(st, task, note=""):
            seen.append((task["attempts"], o.is_cloud(task), note))
            self.write("findings/draft.txt")
            if len(seen) == 1:
                task["_slow_cloud"] = "85 s"
            return "ok"
        self.execute(worker, test=(True, ""))
        self.assertEqual([x[:2] for x in seen], [(1, True), (1, False)])
        self.assertIn("fortsæt derfra", seen[1][2])
        self.assertEqual((self.task["status"], self.task["attempts"]), ("done", 1))

    def cut(self, saved, attempts=2):
        """A worker whose first answers are cut off. Returns the tests that were run and the finished task's milestone."""
        seen, tests = [], []

        def worker(st, task, note=""):
            seen.append(task["attempts"])
            if len(seen) >= attempts:
                self.write("a.txt")
            else:
                if saved:
                    self.write("half.txt")
                task["_cut_off"] = True
            return "ok"

        def test(st, task):
            tests.append(task["attempts"])
            return len(seen) >= attempts, "nej"
        m = {"tasks": [self.task]}
        with mock.patch.object(o, "run_worker", side_effect=worker), mock.patch.object(o, "run_test", side_effect=test),                 mock.patch.object(o, "exec_test", return_value=(True, "")),                 mock.patch.object(o, "review_failure", return_value={"action": "skip", "reason": "r"}) as planner,                 mock.patch.object(o, "review_test", return_value=[]), mock.patch.object(o, "guard_check", return_value=[]),                 mock.patch.object(o, "review_test_failure", return_value=""), mock.patch.object(o, "auto_find_cause"):
            o.execute_task(self.st, None, m, self.task)
        return tests, planner.call_count

    def test_a_cut_off_answer_with_nothing_saved_skips_the_test(self):
        self.assertEqual(self.cut(saved=False), ([2], 0))
        self.assertEqual((self.task["status"], self.task["attempts"]), ("done", 2))
        self.assertEqual([r.get("back") for r in self.task["runs"]], ["full", None])
        self.assertFalse(self.task.get("fails"))       # no test failed
        self.assertNotIn("_cut_off", self.task)

    def test_work_that_was_saved_before_the_cut_is_tested(self):
        self.assertEqual(self.cut(saved=True)[0], [1, 2])

    def test_a_worker_that_is_cut_off_every_time_ends_at_the_planner(self):
        self.assertEqual(self.cut(saved=False, attempts=9), ([2], 1))
        self.assertEqual(self.task["status"], "skipped")

    def test_the_next_attempt_is_told_to_write_in_small_pieces(self):
        self.set(CLOUD=False, CLOUD_ONLY=False, on_strata=lambda: False, on_claude=lambda t: False, tips_for=lambda *a, **k: [])
        ends = [{"kind": "max-tokens"}, {"kind": "completed"}]

        def drive(cmd, prompt, live, final, log, st):
            lines = [json.dumps(e) for e in ({"type": "status", "phase": "step_end", "step": 1, "usage": {"inputTokens": 9, "outputTokens": 32768}},
                                             {"type": "final", "reason": ends[self.task["attempts"] - 1], "text": "Nu skriver jeg det hele:"})]
            o.follow_events(iter(lines), log(".events.jsonl"), final)
            log(".out.txt").write_text(final["answer"], encoding="utf-8")
            log(".err.txt").write_text("", encoding="utf-8")
        with mock.patch.object(o, "_drive_worker", side_effect=drive), mock.patch.object(o.strata_server, "release"):
            self.task["attempts"] = 1
            self.assertIn("ramte loftet på 32.768 tokens", o.run_worker(self.st, self.task))
            self.assertTrue(self.task["_cut_off"])
            self.task["attempts"] = 2
            self.assertNotIn("loftet", o.run_worker(self.st, self.task))
        self.assertNotIn("_cut_off", self.task)        # an attempt that ends as it should clears it
        self.assertIn("højst ca. 150 linjer", (self.st.logs / "M1.T1-2.prompt.txt").read_text(encoding="utf-8"))

    def test_a_worker_stopped_in_a_ring_is_not_approved_on_the_test_alone(self):
        notes = []

        def worker(st, task, note=""):
            notes.append(note)
            self.write("findings/story.md")
            if len(notes) == 1:
                task["_circled"] = True
            return "ok"
        self.execute(worker, test=(True, ""))
        self.assertEqual(len(notes), 2)
        self.assertIn(f"findes ikke endnu: {REPORT}.", notes[1])     # story.md is there
        self.assertIn("FÆRDIG NÅR", notes[1])
        self.assertEqual((self.task["status"], self.task["attempts"]), ("done", 2))
        self.assertEqual([r.get("back") for r in self.task["runs"]], ["circled", None])

    def test_a_worker_that_keeps_going_round_ends_at_the_planner(self):
        seen = []

        def worker(st, task, note=""):
            seen.append(note)
            self.write("a.txt")
            task["_circled"] = True
            return "ok"
        self.set(MAX_ATTEMPTS=3)
        self.execute(worker, test=(True, ""), review={"action": "skip", "reason": "r"})
        self.assertEqual((len(seen), self.task["status"]), (3, "skipped"))
        self.assertNotIn("M1.T1", self.git("log", "--format=%s"))   # nothing was committed as if it were done

    def test_new_settings_reach_the_next_attempt(self):
        self.set(MAX_ATTEMPTS=3, CODE_SIG="code", SETTINGS_SIG="old", TEST_RECHECK="0")
        notes, sig = [], ["old"]

        def worker(st, task, note=""):
            notes.append((task["attempts"], note))
            self.write("a.txt", f"{len(notes)}\n")
            sig[0] = "new"   # the user saves a setting while the worker is at it
            return "ok"
        m = {"tasks": [self.task]}
        with mock.patch.dict(os.environ, {"ORCH_CHILD": "1"}), mock.patch.object(o, "settings_sig", side_effect=lambda: sig[0]):
            with self.assertRaises(SystemExit) as e:
                self.execute(worker, test=(False, "fejl 42"))
            self.assertEqual((e.exception.code, len(notes)), (o.RELOAD_EXIT, 1))
            self.assertIsNone(o.handed_over(m))   # a run the user starts asks about the changes as always
            with mock.patch.dict(os.environ, {"ORCH_RELOADED": "1"}):
                self.assertIs(o.handed_over(m), self.task)
            self.assertEqual((self.root / "a.txt").read_text(encoding="utf-8"), "1\n")   # the work is still there
            self.set(SETTINGS_SIG="new")   # the run has started again
            self.execute(worker, test=(True, ""))
        self.assertEqual(notes[1][0], 2)
        self.assertIn("fejl 42", notes[1][1])
        self.assertEqual(self.task["status"], "done")
        self.assertNotIn("_handover", self.task)

    def test_a_task_goes_on_without_a_restart_when_nothing_was_saved(self):
        self.set(MAX_ATTEMPTS=2, CODE_SIG="code", SETTINGS_SIG="old")
        seen = []
        with mock.patch.dict(os.environ, {"ORCH_CHILD": "1"}), mock.patch.object(o, "settings_sig", return_value="old"), \
                mock.patch.object(o, "code_sig", return_value="newer code"):   # new code waits for the next task
            self.execute(lambda st, t, note="": seen.append(note) or "ok", review={"action": "skip", "reason": "r"})
        self.assertEqual(len(seen), 2)

    def test_the_run_goes_on_with_a_handed_over_task_without_asking(self):
        class Stop(Exception):
            pass
        for reloaded, asked, ran in (("1", 0, 1), ("", 1, 0)):
            self.task["_handover"] = {"note": "n", "resume": ""}
            m = {"title": "M1", "status": "approved", "base": "x", "tasks": [self.task]}
            st = SimpleNamespace(**{**vars(self.st), "current": lambda: m})
            with mock.patch.dict(os.environ, {"ORCH_RELOADED": reloaded}), mock.patch.object(o, "dirty", return_value=[" M a.txt"]), \
                    mock.patch.object(o, "ask", return_value="q") as ask, mock.patch.object(o, "check_pause", return_value=True) as pause, \
                    mock.patch.object(o, "check_reload"), mock.patch.object(o, "import_scores"), mock.patch("builtins.print"), \
                    mock.patch.object(o, "execute_task", side_effect=Stop) as execute:
                try:
                    o.cmd_run(st, None)
                except Stop:
                    pass
            self.assertEqual((ask.call_count, execute.call_count, pause.call_count), (asked, ran, 0))

    def test_the_next_task_starts_locally_while_the_cloud_is_slow(self):
        self.strata(installed=[STRATA])
        self.set(CLOUD_SLOW_UNTIL=time.time() + 600)
        seen = []
        self.execute(lambda st, t, note="": (seen.append(o.is_cloud(t)), self.write("a.txt"), "ok")[-1], test=(True, ""))
        self.assertEqual(seen, [False])

    def test_a_split_keeps_the_notes_and_puts_the_rest_away(self):
        def worker(st, task, note=""):
            self.write("findings/story-strings.txt", "æøå\n")
            self.write(REPORT, "{ half")
            self.write("findings/story.md", "half")
            self.write("findings/other.json", "{ half")
            self.write("helper.py", "print(1)")
            return "x"
        rv = {"action": "split", "reason": "r", "note_to_worker": "", "new_tasks": [{"id": "M1.T1a"}]}
        m = self.execute(worker, review=rv)
        self.assertEqual([t["id"] for t in m["tasks"]], ["M1.T1", "M1.T1a"])
        self.assertEqual(self.git("ls-files", "findings"), "findings/story-strings.txt")
        self.assertEqual([p.name for p in (self.root / "findings").iterdir()], ["story-strings.txt"])
        self.assertFalse((self.root / "helper.py").exists())
        self.assertEqual(self.git("status", "--porcelain"), "")    # so a new task does not start with changes
        self.assertIn("orch: fejlet M1.T1", self.git("stash", "list"))

    def test_only_a_split_keeps_notes(self):
        rv = {"action": "skip", "reason": "r", "note_to_worker": "", "new_tasks": []}
        self.execute(lambda st, t, note="": (self.write("findings/n.txt"), "x")[-1], review=rv)
        self.assertEqual(self.git("ls-files", "findings"), "")

    def test_the_worker_and_the_planner_are_told_about_the_time_limit(self):
        self.set(CLOUD=False, CLOUD_ONLY=False, on_strata=lambda: False, on_claude=lambda t: False, tips_for=lambda *a, **k: [])
        self.task["attempts"] = 1

        def drive(cmd, prompt, live, final, log, st):
            final.update(timed_out=30, waits=(14, 1190))
            log(".out.txt").write_text("nåede kun noter", encoding="utf-8")
            log(".err.txt").write_text("", encoding="utf-8")
        with mock.patch.object(o, "_drive_worker", side_effect=drive), mock.patch.object(o.strata_server, "release"):
            result = o.run_worker(self.st, self.task)
            self.assertIn("tidsgrænsen efter 30 min", result)
            self.task["attempts"] = 2
            o.run_worker(self.st, self.task)
        prompt = (self.st.logs / "M1.T1-2.prompt.txt").read_text(encoding="utf-8")
        self.assertIn("fortsæt derfra", prompt)
        self.assertNotIn("FRA ORCHESTRATOREN", (self.st.logs / "M1.T1-1.prompt.txt").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
