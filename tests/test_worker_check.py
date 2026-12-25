"""📝 Tip while a task runs: the planner looks at the worker, and only one that is not on track gets a message."""
import json, os, re, subprocess, sys, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check, orchestrator, webview, worker_check

TASK = {"id": "M1.T2", "title": "Gem-knap", "prompt": "Lav en gem-knap", "done_when": "Den gemmer", "test": "python t.py",
        "attempts": 1, "status": "pending", "in_progress": True}
LOG = """[10:00:00] ▶ M1.T1 Noget andet (forsøg 1)
[10:01:00]     ⇄ testen fejlede
[10:02:00] ✔ M1.T1 bestået og committet
[10:02:01] ▶ M1.T2 Gem-knap (forsøg 1)
[10:03:00]     ⇄ worker bad om testkørsel uden sandkasse (#1)
[10:04:00]     ⇄ testen fejlede
"""


def call(tool, **args):
    return json.dumps({"type": "tool_call", "tool": tool, "input": args})


class WorkerCheck(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / ".orch"
        self.dir.mkdir()

    def ask(self, question="", **answer):
        """Ask for a tip on the page while M1.T2 runs; the planner gives this answer. Returns what it was asked."""
        (self.dir / "orchestrator.log").write_text(LOG, encoding="utf-8")
        st = SimpleNamespace(dir=self.dir, logs=self.dir, data={"milestones": [{"tasks": [TASK]}]})
        answer = {"tip": "Den retter knappen", "why": "w", "worker_message": "", **answer}
        with mock.patch.multiple(orchestrator, DeepSeekPlanner=mock.Mock(), pcall=mock.Mock(return_value=answer), say=mock.Mock(),
                                 project_context=mock.Mock(return_value="PROJEKTET")), \
                mock.patch.object(webview, "running_task", return_value="M1.T2"), \
                mock.patch.dict(os.environ, {"ORCH_TIP_ID": webview.planner_tip_working(self.dir, question, "M1.T2")}):
            orchestrator.cmd_tip(st, "deepseek", question)
            self.said = orchestrator.say.call_args.args[0]
            return orchestrator.pcall.call_args.args

    def result(self):
        return webview.planner_tip_state(self.dir), [t["text"] for t in webview.read_json(self.dir / "TIPS.json") or []]

    def test_a_worker_on_track_gets_no_tip(self):
        self.ask(verdict="on_track", worker_message="Fortsæt endelig")     # also when the planner writes one all the same
        t, sent = self.result()
        self.assertEqual((sent, t["kept"], t["verdict"], t["worker_message"], t["check"]), ([], "on_track", "on_track", "", "M1.T2"))
        self.assertIn("på rette kurs (intet tip sendt)", self.said)

    def test_a_worker_that_is_stuck_gets_the_tip(self):
        for verdict in ("looping", "off_course"):
            with self.subTest(verdict):
                (self.dir / "TIPS.json").unlink(missing_ok=True)
                self.ask(verdict=verdict, worker_message="Læs fejlen i t.py linje 4")
                t, sent = self.result()
                self.assertEqual((sent, bool(t["sent"]), t["verdict"]), (["Læs fejlen i t.py linje 4"], True, verdict))
                self.assertIn("(tip sendt til workeren)", self.said)

    def test_an_unknown_verdict_is_handled_as_a_tip_before(self):
        self.ask(verdict="måske", worker_message="Gør x")
        t, sent = self.result()
        self.assertEqual((sent, t["verdict"]), (["Gør x"], ""))

    def test_the_planner_sees_the_task_and_what_the_worker_does(self):
        (self.dir / "M1.T2-1.events.jsonl").write_text("\n".join([
            json.dumps({"type": "thinking", "text": "Måske er stien forkert"}), call("read", path="app.py"),
            json.dumps({"type": "tool_result", "result": "def save(): pass"}), '{"type": "tool_ca']), encoding="utf-8")
        (self.dir / "M1.T2-1.bridge1.txt").write_text("KeyError: knap", encoding="utf-8")
        (self.dir / "TIPS.json").write_text(json.dumps([{"id": "a", "text": "Brug den gamle knap", "task": "M1.T2"},
                                                        {"id": "b", "text": "Til en anden", "task": "M1.T1"}]), encoding="utf-8")
        _, label, system, user, schema = self.ask(verdict="on_track")
        for text in ("Lav en gem-knap", "» Måske er stien forkert", "▸ read: ", "← def save(): pass", "KeyError: knap", "Brug den gamle knap",
                     "Testkørsler i forsøget: 1, heraf fejlet: 1, bestået: 0"):   # the failed test of M1.T1 does not count
            self.assertIn(text, user)
        self.assertNotIn("Til en anden", user)
        self.assertNotIn("PROJEKTET", user)            # the whole project only when the user asks about something
        self.assertIn("PROJEKTET", self.ask("Hvad nu?", verdict="on_track")[3])
        self.assertEqual((system, schema), (worker_check.SYSTEM, worker_check.SCHEMA))

    def test_the_same_call_again_is_told_but_not_waiting(self):
        f = self.dir / "e.jsonl"
        f.write_text("\n".join([call("pwsh", command="dir", description=f"Look {i}") for i in range(3)]
                               + [call("job_output", id=1)] * 5 + [call("read", path="a")] * 2), encoding="utf-8")
        seen, again = worker_check.steps(f)
        self.assertEqual((len(seen), len(again)), (10, 1))
        self.assertRegex(again[0], r"^3 gange: pwsh: .*dir")

    def test_steps_of_claude_code_are_read_too(self):
        f = self.dir / "e.jsonl"
        f.write_text("\n".join([
            json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "Jeg ser"}, {"type": "tool_use", "name": "Read", "input": {"file_path": "a.py"}}]}}),
            json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content": "indhold"}]}})]), encoding="utf-8")
        self.assertEqual([s[:9].strip() for s in worker_check.steps(f)[0]], ["» Jeg ser", "▸ read: {"[:9].strip(), "← indho"])

    def test_no_steps_yet(self):
        self.assertEqual(worker_check.steps(self.dir / "none.jsonl"), ([], []))


class Sheet(unittest.TestCase):
    """What the tip sheet shows."""

    def show(self, tip, running=True):
        page = webview.PAGE if hasattr(webview, "PAGE") else Path(webview.__file__).read_text(encoding="utf-8")
        code = re.search(r"^const ptipTask = .*?^}\n", page, re.S | re.M)[0]
        state = {"running": running, "planner_tip": tip, "milestone": {"tasks": [{"id": "M1.T2", "status": "pending", "started": 1}]}}
        js = f"""const els = {{}}; const $ = q => els[q] = els[q] || {{}}; const esc = x => String(x); const hhmm = () => "10:00";
            const curTask = s => s.milestone.tasks[0]; {code}
            ptipRender({json.dumps(state)}); console.log(JSON.stringify(els));"""
        r = subprocess.run(["node", "-"], input=js, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_the_button_says_what_it_does_now(self):
        self.assertIn("tjekke workeren", self.show(None)["#ptipask"]["textContent"])
        self.assertIn("om et tip", self.show(None, running=False)["#ptipask"]["textContent"])

    def test_on_track_has_no_send_button(self):
        html = self.show({"status": "done", "tip": "Fint", "verdict": "on_track", "kept": "on_track", "check": "M1.T2"})["#ptip"]["innerHTML"]
        self.assertIn("På rette kurs", html)
        self.assertNotIn("ptipsend", html)

    def test_stuck_shows_the_verdict_and_the_message(self):
        html = self.show({"status": "done", "tip": "Fast", "verdict": "looping", "sent": True, "delivered": True, "worker_message": "Gør x"})["#ptip"]["innerHTML"]
        self.assertIn("Kører i ring", html)
        self.assertIn("Gør x", html)


if __name__ == "__main__":
    unittest.main()
