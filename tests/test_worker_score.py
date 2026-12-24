"""The review and 1-10 score of the worker model after a milestone."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import worker_score as ws  # noqa: E402


def call(tool, **args):
    return {"type": "tool_call", "tool": tool, "input": args}


class WorkerScoreTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.logs = Path(tmp.name)

    def attempt(self, tid, k, events, model="m-a"):
        (self.logs / f"{tid}-{k}.events.jsonl").write_text("\n".join(map(json.dumps, events)) + "\nnot json\n", encoding="utf-8")
        (self.logs / f"{tid}-{k}.context.json").write_text(json.dumps({"model": model}), encoding="utf-8")

    def milestone(self, **kw):
        return {"title": "M1", "tasks": [{"id": "M1.T1", "title": "x", "status": "done", "attempts": 1, "runs": [], **kw},
                                         {"id": "M1.T2", "title": "never run", "status": "skipped", "attempts": 0}]}

    def test_repeats_ignore_the_description_waiting_and_calls_after_an_edit(self):
        a = ("pwsh", {"command": "t", "description": "one"})
        b = ("pwsh", {"command": "t", "description": "two"})
        self.assertEqual(ws.repeats([a, b, a]), (2, 3))
        self.assertEqual(ws.repeats([a, ("edit", {"f": 1}), b]), (0, 1))
        self.assertEqual(ws.repeats([("job_output", {"id": 1})] * 5), (0, 0))

    def test_reads_both_log_formats(self):
        self.attempt("M1.T1", 1, [call("read", p=1), {"type": "tool_result", "status": "error", "error": {"code": "X"}},
                                  {"type": "tool_result", "status": "completed"}])
        self.attempt("M1.T2", 1, [{"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read", "input": {}}]}},
                                  {"type": "user", "message": {"content": [{"type": "tool_result", "is_error": True}]}},
                                  {"type": "user", "message": {"content": "text"}}])
        for t in ("M1.T1", "M1.T2"):
            calls, errors = ws.calls_of(self.logs / f"{t}-1.events.jsonl")
            self.assertEqual((len(calls), errors), (1, 1))

    def test_calculated_score_falls_with_trouble(self):
        self.attempt("M1.T1", 1, [call("read", p=1)])
        good = ws.score_milestone(self.logs, self.milestone(), [])
        self.assertEqual((good["by"], good["workers"][0]["score"], good["facts"]["tasks"]), ("", 10, 1))
        self.attempt("M1.T1", 1, [call("read", p=1)] * 6)
        self.attempt("M1.T1", 2, [call("read", p=1)] * 6)
        bad = ws.score_milestone(self.logs, self.milestone(attempts=2, fails=2), [])
        self.assertEqual(bad["workers"][0]["score"], 5)
        self.assertEqual(bad["facts"]["repeated"], 10)

    def test_next_judge_takes_over_and_a_bad_answer_never_raises(self):
        self.attempt("M1.T1", 1, [])
        ok = {"workers": [{"model": "m-a", "score": 14, "review": "Fint.", "good": ["a"] * 9, "bad": []}]}
        said = []
        r = ws.score_milestone(self.logs, self.milestone(), [("A", mock.Mock(side_effect=RuntimeError("limit"))),
                                                             ("B", lambda *a: {"workers": [{"score": "x"}]}), ("C", lambda *a: None),
                                                             ("D", lambda *a: ok)], said.append)
        self.assertEqual((r["by"], r["workers"][0]["score"], len(r["workers"][0]["good"]), len(said)), ("D", 10, 3, 3))

    def test_every_model_gets_its_own_score(self):
        self.attempt("M1.T1", 1, [], "m-a")
        self.attempt("M1.T1", 2, [], "claude-opus")
        m = self.milestone(attempts=2, fails=1)
        one = {"workers": [{"model": "m-a", "score": 3, "review": "", "good": [], "bad": []}]}
        self.assertEqual(ws.score_milestone(self.logs, m, [("A", lambda *a: one)], lambda t: None)["by"], "")   # one is missing
        self.assertEqual({w["model"] for w in ws.calculated(ws.milestone_facts(self.logs, m), m)}, {"m-a", "claude-opus"})

    def test_the_judge_gets_the_whole_summary(self):
        self.attempt("M1.T1", 1, [])
        m = self.milestone(result="Start af resumeet. " + "x" * 2000)
        self.assertIn("Start af resumeet.", ws.prompt(self.logs, m, ws.milestone_facts(self.logs, m)))
        self.assertIn("never criticise one for a missing start", " ".join(ws.SYSTEM.split()))

    def test_not_reviewed_is_not_no_findings(self):
        self.attempt("M1.T1", 1, [])
        text = lambda m: ws.prompt(self.logs, m, ws.milestone_facts(self.logs, m))
        plain = self.milestone()
        self.assertFalse(ws.reviewed(plain))
        self.assertIn("not reviewed: nobody", text(plain))
        self.assertIn('"test_reviewed": false', text(plain))
        seen = {**self.milestone(), "review": {"summary": "ok", "findings": []}}
        self.assertTrue(ws.reviewed(seen))
        self.assertTrue(text(seen).split("important findings\n")[1].startswith("none"))
        for k in ("_test_review", "review_notes", "test_review_retry"):
            self.assertTrue(ws.reviewed(self.milestone(**{k: {"sig": "x"}})))

    def test_long_review_ends_at_a_sentence(self):
        self.assertEqual(ws.short("a" * 100 + ". " + "b" * 400), "a" * 100 + ".")
        self.assertTrue(ws.short("ord " * 200).endswith("ord …"))
        self.assertEqual(ws.short(" Kort  tekst. "), "Kort tekst.")

    def test_no_attempts_gives_no_score(self):
        self.assertIsNone(ws.score_milestone(self.logs, {"tasks": []}, []))


class AverageTest(unittest.TestCase):
    def test_average_over_projects(self):
        import webview
        ms = lambda by, *w: {"worker_score": {"by": by, "workers": [{"model": m, "score": s} for m, s in w]}}
        plans = {"a": {"milestones": [ms("Claude", ("x", 5), ("q:latest", 8)), ms("", ("x", 10), ("y", 9)), {"title": "none"}, {"worker_score": "bad"}]},
                 "b": {"milestones": [ms("DeepSeek", ("x", 8), ("z", "?"))]}, "c": {}}
        with mock.patch.object(webview, "projects", return_value=[(k, Path(k)) for k in plans]), \
                mock.patch.object(webview, "read_plan", lambda o: plans[o.parent.name]):
            r = webview.worker_scores()
        row = lambda avg, n, judged, reviewed=False: {"avg": avg, "n": n, "judged": judged, "reviewed": reviewed}
        self.assertEqual(r, {"x": row(6.5, 2, True), "q": row(8.0, 1, True), "y": row(9.0, 1, False)})
        plans["a"]["milestones"][0]["review"] = {"findings": []}      # x was reviewed once: only that score counts now
        with mock.patch.object(webview, "projects", return_value=[(k, Path(k)) for k in plans]), \
                mock.patch.object(webview, "read_plan", lambda o: plans[o.parent.name]):
            r = webview.worker_scores(items=True)
        self.assertEqual({k: r["x"][k] for k in ("avg", "n", "reviewed")}, {"avg": 5.0, "n": 1, "reviewed": True})
        self.assertEqual(sorted(i["reviewed"] for i in r["x"]["items"]), [False, False, True])


class RunTest(unittest.TestCase):
    """score_workers in the run: who is asked, and that a local project sends nothing."""

    def run_it(self, **patch):
        import orchestrator as o
        st, m = mock.Mock(logs=Path(".")), {"title": "M1", "tasks": []}
        ws_ret = {"by": "x", "workers": [{"model": "m", "score": 7, "review": "r"}], "facts": {}}
        base = {"WORKER_SCORE": "claude", "WORKER": "dsh", "CLOUD": False, "REVIEWER": None, "ACTIVE_PLANNER": None, "say": lambda *a: None}
        with mock.patch.multiple(o, **{**base, **patch}), mock.patch.object(ws, "score_milestone", return_value=ws_ret) as f:
            o.score_workers(st, m)
        return o, m, [n for n, _ in f.call_args[0][2]] if f.called else None

    def test_judges(self):
        local = mock.Mock()
        local.name = "local"
        self.assertEqual(self.run_it(ACTIVE_PLANNER=local)[2], [])
        self.assertEqual(self.run_it(ACTIVE_PLANNER=local, WORKER="claude")[2], ["Claude"])
        self.assertEqual(self.run_it(REVIEWER=mock.Mock())[2], ["Claude", "DeepSeek"])
        self.assertEqual(self.run_it(REVIEWER=mock.Mock(), WORKER_SCORE="deepseek")[2], ["DeepSeek"])
        self.assertIsNone(self.run_it(WORKER_SCORE="0")[2])

    def test_claude_answer_with_and_without_the_result_wrapper(self):
        import orchestrator as o
        for out in ({"workers": []}, {"type": "result", "structured_output": {"workers": []}}, {"type": "result", "result": '{"workers": []}'}):
            with mock.patch.object(o.shutil, "which", return_value="claude"), \
                    mock.patch.object(o, "run_capped", return_value=(0, json.dumps(out), "")):
                self.assertEqual(o.claude_cli_call("s", "u", {}, live=False), {"workers": []})
        with mock.patch.object(o.shutil, "which", return_value="claude"), \
                mock.patch.object(o, "run_capped", return_value=(0, json.dumps({"type": "result", "is_error": True, "result": "limit"}), "")):
            self.assertRaises(RuntimeError, o.claude_cli_call, "s", "u", {}, live=False)

    @unittest.skipUnless(os.name == "nt", "cmd.exe")
    def test_the_whole_instruction_and_the_model_reach_claude(self):
        """claude is a .cmd file on Windows, and cmd.exe cuts an argument at its first line break."""
        import orchestrator as o
        with tempfile.TemporaryDirectory() as d:
            fake = Path(d) / "fake.py"
            fake.write_text("import json, sys\na = sys.argv\n"
                            "rules = open(a[a.index('--system-prompt-file') + 1], encoding='utf-8').read()\n"
                            "print(json.dumps({'type': 'result', 'structured_output': {'rules': rules, 'model': a[a.index('--model') + 1],"
                            " 'effort': a[a.index('--effort') + 1], 'asked': sys.stdin.buffer.read().decode('utf-8')}}))\n", encoding="utf-8")
            cmd = Path(d) / "claude.cmd"
            cmd.write_text(f'@"{sys.executable}" "{fake}" %*\n', encoding="utf-8")
            with mock.patch.object(o.shutil, "which", return_value=str(cmd)):
                r = o.claude_cli_call("første\nanden\n", "spørgsmål\nmere", {"type": "object"}, live=False, model="opus", effort="max")
        self.assertEqual(r, {"rules": "første\nanden\n", "model": "opus", "effort": "max", "asked": "spørgsmål\nmere"})

    def test_scores_from_outside_are_saved_by_the_run(self):
        import orchestrator as o
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "worker_scores.json"
            sc = {"by": "Claude", "workers": [{"model": "x", "score": 8}]}
            st = mock.Mock(logs=Path(d), data={"milestones": [
                {"title": "A", "status": "done"}, {"title": "B", "status": "approved"}, {"title": "C", "status": "done", "worker_score": {"old": 1}}]})
            f.write_text(json.dumps([{"title": t, "score": sc} for t in "ABC"]), encoding="utf-8")
            with mock.patch.object(o, "say"):
                o.import_scores(st)
                self.assertEqual([m.get("worker_score") for m in st.data["milestones"]], [sc, None, {"old": 1}])
                st.save.assert_called_once()
                self.assertFalse(f.exists())
                f.write_text("{broken", encoding="utf-8")
                o.import_scores(st)
            self.assertFalse(f.exists())
            st.save.assert_called_once()

    def test_saved_on_the_milestone(self):
        o, m, _ = self.run_it()
        self.assertEqual(o.score_text(m), "m 7/10")
        self.assertEqual(o.score_text({}), "")


if __name__ == "__main__":
    unittest.main()
