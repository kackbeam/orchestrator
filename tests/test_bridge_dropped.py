"""A test the worker has given up on: it is stopped when a new one is ordered, so the new one does not wait behind it.
Also when the final check may reuse the worker's passing test.
Real processes: the helper script the worker runs, the bridge's thread and the task's test."""
import json, os, subprocess, sys, time, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import orchestrator as o
from test_test_review import Project

# Runs until .orch/slip exists; tells its pid.
SLOW = """import os, time
open('.orch/pid', 'w').write(str(os.getpid()))
t = time.time()
while not os.path.exists('.orch/slip') and time.time() - t < 60: time.sleep(.1)
print('den langsomme')"""


class Dropped(Project):
    def setUp(self):
        super().setUp()
        self.log = []
        for name, new in (("say", self.log.append), ("BRIDGE_GONE_S", 3), ("TEST_REVIEWER", None), ("REVIEWER", None),
                          ("LAST_BRIDGE_PASS", None)):
            p = mock.patch.object(o, name, new)
            p.start()
            self.addCleanup(p.stop)
        self.write_test(SLOW)
        self.bridge = o.TestBridge(self.st, self.task).start()
        self.addCleanup(self.bridge.stop)
        self.addCleanup(self.let_go)

    def let_go(self):
        (self.root / ".orch" / "slip").write_text("", encoding="utf-8")

    def order(self, *args):
        p = subprocess.Popen([sys.executable, str(self.bridge.helper), *args], stdout=subprocess.PIPE, text=True)
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        return p

    def until(self, what, seconds=30):
        end = time.time() + seconds
        while not what():
            self.assertLess(time.time(), end, self.log)
            time.sleep(.1)

    def given_up(self):
        """Order the slow test, let it start and stop the helper as dsh's job_kill does: its id."""
        p = self.order()
        rid = p.stdout.readline().split()[1]
        self.until((self.root / ".orch" / "pid").exists)
        p.kill()
        return rid

    def running(self):
        pid = (self.root / ".orch" / "pid").read_text(encoding="utf-8")
        return pid in subprocess.run(["tasklist", "/NH", "/FI", f"PID eq {pid}"], capture_output=True, text=True).stdout

    def test_a_new_order_stops_the_old_test(self):
        old = self.given_up()
        self.write_test("print('den nye')")
        out, _ = (p := self.order()).communicate(timeout=40)
        self.assertEqual(p.returncode, 0, out)
        self.assertIn("den nye", out)
        self.assertFalse(self.running())
        self.assertEqual([l.strip()[:16] for l in self.log if "⇄ testen" in l], ["⇄ testen afbrudt", "⇄ testen bestod"])
        out, _ = (p := self.order("--vent", old)).communicate(timeout=20)   # it learns why, and does not wait for ever
        self.assertEqual(p.returncode, 2)
        self.assertIn("afbrudt", out)

    def test_waiting_without_a_number_never_orders_a_new_test(self):
        for i, args in enumerate([["--vent"], ["--vent", ""], ["--vent", "forkert"]]):
            with self.subTest(args=args):
                for f in ("slip", "pid"):
                    (self.root / ".orch" / f).unlink(missing_ok=True)
                rid = self.given_up()
                self.write_test(SLOW + f"  # {i}")   # changed files: a new order would stop the running test
                p = self.order(*args)
                self.assertIn(rid, p.stdout.readline())
                if not i:
                    time.sleep(4)   # longer than BRIDGE_GONE_S
                self.assertTrue(self.running())
                self.let_go()
                out, _ = p.communicate(timeout=30)
                self.assertEqual(p.returncode, 0, out)
                self.assertIn("den langsomme", out)
                self.assertEqual(self.bridge.runs, i + 1)
        self.assertFalse([l for l in self.log if "afbrudt" in l])

    def test_nothing_to_wait_for_is_said_at_once(self):
        out, _ = (p := self.order("--vent")).communicate(timeout=15)
        self.assertEqual(p.returncode, 2, out)
        self.assertIn("ingen testkoersel", out)
        self.assertEqual(self.bridge.runs, 0)

    def test_with_the_same_files_the_running_test_answers_the_new_order(self):
        self.given_up()
        p = self.order()
        self.until(lambda: any("filerne er de samme" in l for l in self.log))
        self.assertTrue(self.running())
        self.let_go()
        out, _ = p.communicate(timeout=30)
        self.assertEqual(p.returncode, 0, out)
        self.assertIn("den langsomme", out)
        self.assertEqual(self.bridge.runs, 1)

    def test_without_a_new_order_it_runs_on_and_can_be_fetched(self):
        rid = self.given_up()
        time.sleep(5)
        self.assertTrue(self.running())
        self.let_go()
        out, _ = (p := self.order("--vent", rid)).communicate(timeout=30)
        self.assertEqual(p.returncode, 0, out)
        self.assertIn("den langsomme", out)

    def test_a_test_someone_waits_for_is_never_stopped(self):
        first = self.order()
        self.until((self.root / ".orch" / "pid").exists)
        self.write_test("print('den nye')")
        second = self.order()
        time.sleep(5)
        self.assertTrue(self.running())
        self.let_go()
        self.assertIn("den langsomme", first.communicate(timeout=30)[0])
        self.assertIn("den nye", second.communicate(timeout=30)[0])
        self.assertEqual(self.bridge.runs, 2)


class Reuse(Project):
    """The final check may only reuse a passing run of the files as they are now."""

    def final(self, during=None, after=None):
        """The worker's test passes; files may change while it runs or after it: how often the final check runs it."""
        ran = []

        def run(st, task, tag, cancel=None):
            ran.append(tag)
            if during and tag != "test":
                during()
            return True, "output"
        b = o.TestBridge(self.st, self.task)
        b.dir.mkdir(exist_ok=True)
        with mock.patch.object(o, "exec_test", run), mock.patch.object(o, "LAST_BRIDGE_PASS", None), \
                mock.patch.object(o, "TEST_REVIEWER", None), mock.patch.object(o, "REVIEWER", None):
            b._answer("r")
            if after:
                after()
            self.assertEqual(o.run_test(self.st, self.task), (True, "output"))
        return ran.count("test")

    def test_the_same_files_are_not_tested_twice(self):
        self.assertEqual(self.final(), 0)

    def meanwhile(self, name, args):
        """The worker uses a tool, and a file changes, while the test runs."""
        def both():
            o.worker_acts(name, args)
            self.write_test("print(2)")
        return self.final(during=both)

    def test_an_edit_while_the_test_ran_is_tested(self):
        self.assertEqual(self.meanwhile("edit", {"file_path": "app.py"}), 1)
        self.assertEqual(self.final(during=lambda: (o.say_agent("subagent agent-1 ▸ write: app.py"), self.write_test("print(4)"))), 1)

    def test_what_the_test_itself_writes_costs_no_extra_run(self):
        self.assertEqual(self.final(during=lambda: self.write_test("print(5)")), 0)
        for n, (name, args) in enumerate((("job_output", {"job_id": "x"}), ("wait_agent", {}), ("read", {"file_path": "a"}),
                                          ("pwsh", {"command": "python .orch\\logs\\bridge\\koer_test.py --vent ab12"}))):
            with self.subTest(name):
                self.write_test(f"print({n})")
                self.assertEqual(self.meanwhile(name, args), 0)

    def test_an_order_with_more_in_it_counts(self):
        self.assertEqual(self.meanwhile("pwsh", {"command": "python koer_test.py; Set-Content app.py x"}), 1)

    def test_the_workers_steps_are_counted(self):
        events = [json.dumps({"type": "tool_call", "tool": t, "input": i}) + "\n" for t, i in (
            ("read", {"file_path": "a"}), ("edit", {"file_path": "a"}), ("pwsh", {"command": "git status"}))]
        before = o.WORKER_ACTS
        o.follow_events(events, self.root / "events.jsonl", {})
        self.assertEqual(o.WORKER_ACTS - before, 2)

    def test_an_edit_after_the_test_is_tested(self):
        self.assertEqual(self.final(after=lambda: self.write_test("print(3)")), 1)

    def test_when_git_cannot_tell_it_is_tested(self):
        with mock.patch.object(o, "tree_fingerprint", return_value=None):
            self.assertEqual(self.final(), 1)


class NoGuess(Project):
    def test_without_a_sign_of_life_nothing_is_stopped(self):
        b = o.TestBridge(self.st, self.task)
        b.dir.mkdir()
        b.ids = ["old"]
        (b.dir / "request-new.txt").write_text("new", encoding="utf-8")
        self.assertFalse(b._dropped())
        (b.dir / "alive-old.txt").write_text("1", encoding="utf-8")
        self.assertFalse(b._dropped())
        long_ago = time.time() - o.BRIDGE_GONE_S - 5
        os.utime(b.dir / "alive-old.txt", (long_ago, long_ago))
        self.assertTrue(b._dropped())
        (b.dir / "alive-new.txt").write_text("1", encoding="utf-8")
        os.utime(b.dir / "alive-new.txt", (long_ago, long_ago))   # nobody waits for the new one either
        self.assertFalse(b._dropped())


if __name__ == "__main__":
    unittest.main()
