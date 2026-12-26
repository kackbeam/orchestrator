"""🏁 Is the project finished: the planner's word, the Færdig-tjek, the locked start, and 📦 the archive."""
import json, os, shutil, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check
import finish_check as fc
import milestone_test as mt
import orchestrator as o
import webview

GOOD = {"summary": "Appen virker.", "points": [{"point": "Forside", "status": "met", "note": "M1.T1", "wish": ""}]}
MISSING = {"summary": "Der mangler noget.", "points": [{"point": "Forside", "status": "met", "note": "", "wish": "x"},
                                                       {"point": "Eksport", "status": "missing", "note": "findes ikke", "wish": "Lav en eksport til CSV"}]}


def task(tid, status="done", test="python ok.py", **kw):
    return {"id": tid, "title": "opgave " + tid, "test": test, "status": status, "attempts": 1, **kw}


class Project(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.p, self.other = self.root / "demo", self.root / "other"
        self.orch = self.p / ".orch"
        for d in (self.p, self.other):
            (d / ".orch" / "logs").mkdir(parents=True)
        (self.other / ".orch" / "plan.json").write_text('{"milestones": []}', encoding="utf-8")
        (self.p / "ok.py").write_text("print('alt er godt')\n", encoding="utf-8")
        (self.p / "bad.py").write_text("print('noget er galt'); raise SystemExit(1)\n", encoding="utf-8")
        (self.p / ".gitignore").write_text(".orch/\n", encoding="utf-8")
        for a in (["init", "-q"], ["config", "user.name", "t"], ["config", "user.email", "t@example.invalid"], ["add", "-A"], ["commit", "-qm", "start"]):
            self.git(*a)
        for k, v in (("PROJECTS_FILE", "projects.json"), ("QUEUE_FILE", "queue.json"), ("LINE_FILE", "line.json")):
            self.patch(webview, k, self.root / v)
        self.ask = self.patch(webview, "ask_planner", mock.Mock())
        self.launch = self.patch(webview, "launch_run", mock.Mock())
        self.patch(o, "say", mock.Mock())
        self.notify = self.patch(o, "notify", mock.Mock())
        webview.PROJECTS_FILE.write_text(json.dumps({"projects": [{"path": str(self.p)}, {"path": str(self.other)}]}), encoding="utf-8")
        self.pid = webview.project_id(self.p)
        self.plan([task("M1.T1")])

    def patch(self, target, name, new):
        p = mock.patch.object(target, name, new)
        p.start()
        self.addCleanup(p.stop)
        return new

    def git(self, *a):
        return subprocess.run(["git", "-C", str(self.p), *a], check=True, capture_output=True, text=True).stdout.strip()

    def plan(self, tasks, status="done", goal="En app", **more):
        data = {"goal": goal, "milestones": [{"title": "M1: del", "status": status, "finished_at": time.time() + 60, "tasks": tasks, **more}]}
        (self.orch / "plan.json").write_text(json.dumps(data), encoding="utf-8")
        webview._PLAN_CACHE.clear()
        return data

    def wishes(self, *statuses):
        (self.orch / "WISHES.json").write_text(json.dumps([{"id": str(i), "text": f"ønske {i}", "status": s} for i, s in enumerate(statuses)]), encoding="utf-8")

    def data(self):
        return json.loads((self.orch / "plan.json").read_text(encoding="utf-8"))

    def mark(self, reason="Alt er lavet."):
        fc.mark(self.orch, self.data(), reason, "opencode")

    def finished(self):
        return fc.finished(self.orch, self.data())

    def post(self, path, **body):
        cls = type("H", (), {"orch": None, "orch_default": None, "_send": lambda s, code, data, **kw: (code, data)})
        return webview._route_projects(cls(), path, {"id": self.pid, **body})

    def names(self, **kw):
        return [d.name for _, d in webview.projects(**kw)]


class PlannersWord(Project):
    def test_it_counts_until_there_is_something_new(self):
        self.assertIsNone(self.finished())
        self.mark()
        self.assertEqual((self.finished()["reason"], self.finished()["planner"]), ("Alt er lavet.", "opencode"))
        self.wishes("done", "deferred")
        self.assertTrue(self.finished())
        self.wishes("waiting")
        self.assertIsNone(self.finished())
        self.wishes("done")
        (self.orch / "USER_NOTE.txt").write_text("Lav også en app", encoding="utf-8")
        self.assertIsNone(self.finished())
        (self.orch / "USER_NOTE.txt").unlink()
        self.assertTrue(self.finished())
        self.plan([task("M1.T1")], goal="En større app")
        self.assertIsNone(self.finished())

    def test_an_open_milestone_is_never_finished(self):
        self.plan([task("M1.T1", "pending")], status="approved")
        self.mark()
        self.assertIsNone(self.finished())

    def test_a_run_from_before_the_reason_was_kept(self):
        log = self.orch / "logs" / "orchestrator.log"
        old = "===== 2026-12-25 orchestrator startet (pid 5) =====\n[22:49:22] Planneren vurderer, at målet er nået. Færdig.\n"
        log.write_text(old, encoding="utf-8")
        os.utime(log, (time.time() + 60,) * 2)
        self.assertEqual(self.finished()["reason"], "")
        log.write_text(old + "===== 2026-12-26 orchestrator startet (pid 6) =====\n[10:00:00] Worker: dsh\n", encoding="utf-8")
        os.utime(log, (time.time() + 60,) * 2)
        self.assertIsNone(self.finished())
        log.write_text(old, encoding="utf-8")
        os.utime(log, (time.time() - 600,) * 2)      # the plan was changed after that run
        self.assertIsNone(self.finished())

    def test_the_run_keeps_the_planners_reason(self):
        st = o.State(self.p)
        planner = SimpleNamespace(name="deepseek", call=lambda *a, **k: {"goal_complete": True, "tasks": [], "rationale": "Målet er\nnået."})
        with mock.patch.object(o, "project_context", return_value=""), mock.patch.object(o, "WISHES_FILE", None), \
                mock.patch.object(o, "ACTIVE_PLANNER", None):
            o.cmd_run(st, planner)
        self.assertEqual(self.finished()["reason"], "Målet er nået.")
        self.assertIn("Målet er nået.", self.notify.call_args[0][0])

    def test_start_asks_first_and_can_be_forced(self):
        self.mark()
        code, out = self.post("/api/start")
        self.assertEqual((code, out["finished"]), (409, True))
        self.assertEqual(self.post("/api/line", action="add")[0], 409)
        self.launch.assert_not_called()
        self.assertEqual(self.post("/api/start", again=True)[0], 200)
        self.launch.assert_called_once()

    def test_a_wish_makes_it_start_as_usual(self):
        self.mark()
        self.wishes("waiting")
        self.assertEqual(self.post("/api/start")[0], 200)

    def test_the_page_says_finished(self):
        self.mark()
        row = next(x for x in webview.projects_info(self.orch)["projects"] if x["name"] == "demo")
        self.assertEqual(row["finish"], {"finished": True, "check": ""})
        self.assertEqual(webview.project_state(self.orch)["finished"]["reason"], "Alt er lavet.")


class Verdict(unittest.TestCase):
    def v(self, *points, test="ok", level="ok", judged=True):
        return fc.verdict([{"level": level}], {"status": test}, [{"status": s} for s in points] if judged else None)

    def test_the_model_cannot_call_it_finished_on_its_own(self):
        self.assertEqual(self.v("met"), "yes")
        self.assertEqual(self.v("met", "user"), "user")
        self.assertEqual(self.v("met", test="failed"), "no")
        self.assertEqual(self.v("met", level="bad"), "no")
        self.assertEqual(self.v("met", "missing"), "no")
        for x in (self.v("met", "unsure"), self.v("met", level="warn"), self.v("met", test="none"), self.v(judged=False)):
            self.assertEqual(x, "look")

    def test_an_answer_with_holes_is_mended_or_refused(self):
        a = fc.clean_answer({"summary": "s", "points": [{"point": "A", "status": "måske"}, {"point": "B", "status": "missing"}, {"status": "met"}, 7]})
        self.assertEqual([(p["point"], p["status"], p["wish"]) for p in a["points"]], [("A", "unsure", ""), ("B", "missing", "B")])
        for bad in (None, {}, {"summary": "", "points": []}, {"summary": "fint", "points": []}):
            with self.assertRaises(RuntimeError):
                fc.clean_answer(bad)


class Facts(Project):
    def rows(self):
        return {r["key"]: r for r in fc.facts(self.orch, self.data())}

    def test_a_split_task_is_not_given_up(self):
        self.plan([task("M1.T1", "failed"), task("M1.T1a"), task("M1.T2", "failed"), task("M1.T3", "skipped")])
        r = self.rows()
        self.assertEqual([x.split(":")[0] for x in r["given_up"]["items"]], ["M1.T2", "M1.T3"])
        self.assertNotIn("open", r)
        self.assertIn("1 opgave har", r["tasks"]["text"])

    def test_what_is_open(self):
        self.plan([task("M1.T1"), task("M1.T2", "pending")], status="approved")
        self.wishes("planned", "deferred", "done")
        r = self.rows()
        self.assertEqual((r["open"]["level"], r["wishes"]["level"], r["deferred"]["level"]), ("bad", "bad", "warn"))

    def test_the_review_and_what_was_committed_since(self):
        found = [{"severity": "important", "file": "a.py", "problem": "går ned"}, {"severity": "minor", "file": "b.py", "problem": "navn"}]
        self.plan([task("M1.T1")], review={"findings": found}, doc_gate={"ok": False, "note": "gaten er rød"}, finished_at=time.time() - 3600)
        r = self.rows()
        self.assertEqual((r["review"]["level"], r["doc_gate"]["level"]), ("warn", "warn"))
        self.assertIn("1 commit siden", r["review"]["items"][0])
        self.assertEqual(r["review"]["items"][1:], ["a.py: går ned"])

    def test_git(self):
        self.assertEqual((self.rows()["git"]["level"], self.rows()["git"]["text"]), ("warn", "Projektet ligger kun på denne pc"))
        subprocess.run(["git", "init", "-q", "--bare", str(self.root / "far.git")], check=True)
        self.git("remote", "add", "origin", str(self.root / "far.git"))
        self.git("push", "-q", "-u", "origin", "HEAD")
        self.assertEqual(self.rows()["git"]["level"], "ok")
        (self.p / "ok.py").write_text("print('nyt')\n", encoding="utf-8")
        self.assertIn("1 ændring", self.rows()["git"]["text"])


@unittest.skipUnless(os.name == "nt", "PowerShell")
class Check(Project):
    """The check as the page orders it. The test is a real command in a real project; only the model is not."""

    def check(self, answer=GOOD, action="start"):
        code, out = self.post("/api/project-finish", action=action)
        self.assertEqual((code, out.get("error")), (200, None))
        self.ask.assert_called_with(self.orch, "--finish-check")
        kw = {"side_effect": answer} if isinstance(answer, Exception) else {"return_value": ("Claude (opus)", answer)}
        with mock.patch.object(o, "finish_judge", **kw) as judge:
            o.cmd_finish_check(o.State(self.p), "deepseek")
        self.judge = judge
        return webview.finish_info(self.p)

    def test_from_order_to_verdict(self):
        self.assertEqual(webview.finish_info(self.p)["test"], "python ok.py")
        d = self.check()
        c = d["check"]
        self.assertEqual((c["status"], c["test"]["status"], c["by"], c["stale"]), ("done", "ok", "Claude (opus)", False))
        self.assertIn("alt er godt", c["test"]["out"])
        self.assertEqual(c["verdict"], "look")      # the project has no copy anywhere else
        text = self.judge.call_args[0][3]
        for part in ("En app", "M1: del", "alt er godt", "Projektet ligger kun på denne pc"):
            self.assertIn(part, text)
        self.assertEqual(self.git("status", "--porcelain"), "")
        row = next(x for x in webview.projects_info(self.orch)["projects"] if x["name"] == "demo")
        self.assertEqual(row["finish"]["check"], "look")

    def test_a_failed_test_beats_a_happy_model(self):
        self.plan([task("M1.T1", test="python bad.py")])
        c = self.check()["check"]
        self.assertEqual((c["test"]["status"], c["verdict"]), ("failed", "no"))
        self.assertIn("noget er galt", c["test"]["out"])

    def test_what_is_missing_becomes_a_wish_once(self):
        self.check(MISSING)
        self.assertEqual(self.post("/api/project-finish", action="wish", point=0)[0], 409)      # nothing is missing there
        self.assertEqual(self.post("/api/project-finish", action="wish", point=1)[0], 200)
        self.assertEqual(self.post("/api/project-finish", action="wish", point=1)[0], 409)
        for bad in (-1, 9, "1", None, True):
            self.assertEqual(self.post("/api/project-finish", action="wish", point=bad)[0], 409)
        self.assertEqual([(w["text"], w["status"]) for w in json.loads((self.orch / "WISHES.json").read_text(encoding="utf-8"))],
                         [("Lav en eksport til CSV", "waiting")])

    def test_without_a_model_the_facts_are_kept_and_it_can_be_asked_again(self):
        d = self.check(RuntimeError("grænsen er nået"))
        self.assertEqual((d["check"]["status"], d["check"]["judge_error"], d["judge_only"]), ("done", "grænsen er nået", True))
        with mock.patch.object(mt, "run", side_effect=AssertionError("the test must not run again")):
            c = self.check(GOOD, "judge")["check"]
        self.assertEqual((c["by"], c["test"]["status"]), ("Claude (opus)", "ok"))
        self.assertNotIn("judge_error", c)

    def test_changed_code_needs_the_whole_check(self):
        self.check(RuntimeError("nede"))
        self.git("commit", "-q", "--allow-empty", "-m", "nyt")
        d = webview.finish_info(self.p)
        self.assertEqual((d["check"]["stale"], d["judge_only"]), (True, False))
        self.assertEqual(self.post("/api/project-finish", action="judge")[0], 409)

    def test_nothing_starts_in_the_middle_of_it(self):
        self.assertEqual(self.post("/api/project-finish", action="start")[0], 200)
        for path, body in (("/api/project-finish", {"action": "start"}), ("/api/start", {}), ("/api/start", {"again": True}),
                           ("/api/project-archive", {"on": True}), ("/api/project-remove", {})):
            self.assertEqual(self.post(path, **body)[0], 409, path)
        self.assertEqual(self.post("/api/project-finish", action="stop")[0], 200)
        with mock.patch.object(o, "finish_judge") as judge:
            o.cmd_finish_check(o.State(self.p), "deepseek")      # the process that was on its way
        judge.assert_not_called()
        self.assertEqual(fc.read(self.orch)["status"], "stopped")
        self.assertEqual(self.post("/api/start")[0], 200)

    def test_a_check_that_died_does_not_lock_the_project(self):
        self.post("/api/project-finish", action="start")
        r = json.loads((self.orch / fc.CHECK_FILE).read_text(encoding="utf-8"))
        (self.orch / fc.CHECK_FILE).write_text(json.dumps({**r, "started": time.time() - 60}), encoding="utf-8")
        self.assertEqual(fc.read(self.orch)["status"], "error")
        self.assertEqual(self.post("/api/start")[0], 200)

    def test_not_while_the_project_runs(self):
        with mock.patch.object(webview, "project_running", return_value=True):
            self.assertEqual(self.post("/api/project-finish", action="start")[0], 409)
        self.ask.assert_not_called()


class Judge(unittest.TestCase):
    def pick(self, choice="", planner="deepseek", key="k", **settings):
        made = []

        def make(c):
            made.append(c)
            r = o.ClaudeReviewer("opus")
            return r if key else None
        with mock.patch.dict(os.environ, {"ORCH_FINISH_JUDGE": choice}), mock.patch.object(o, "SETTINGS", settings), \
                mock.patch.object(o, "make_reviewer", make), mock.patch.object(o, "pcall", return_value=GOOD):
            try:
                o.finish_judge(None, planner, "s", "u", fc.SCHEMA)
            except RuntimeError as e:
                return str(e)
        return made[0]

    def test_claude_unless_another_is_chosen(self):
        self.assertEqual(self.pick(), "claude:opus")
        self.assertEqual(self.pick("claude"), "claude:opus")
        self.assertEqual(self.pick("gemini:g-1"), "gemini:g-1")
        self.assertIn("slået fra", self.pick("off"))
        self.assertIn("API-nøglen mangler", self.pick("gemini:g-1", key=""))

    def test_a_project_that_stays_on_the_machine_is_not_sent_away(self):
        self.assertIn("Skyen er slået fra", self.pick(planner="local", cloud="off"))
        self.assertIn("Skyen er slået fra", self.pick("gemini:g", cloud="off"))
        self.assertEqual(self.pick("local:q", planner="local", cloud="off"), "local:q")
        self.assertEqual(self.pick(planner="claude", cloud="off"), "claude:opus")

    def test_the_setting_is_checked(self):
        for v, ok in (("claude:opus", True), ("off", True), ("local:qwen4", True), ("nogen:x", False)):
            self.assertEqual(webview.clean_settings({"finish_judge": v})[1] is None, ok, v)


class Archive(Project):
    def test_away_and_back(self):
        webview.line_edit(self.pid, "add")
        self.assertEqual(self.post("/api/project-archive", on=True)[0], 200)
        self.assertEqual((self.names(), sorted(self.names(archived=True))), (["other"], ["demo", "other"]))
        self.assertEqual(webview.line_read()["ids"], [])
        self.assertTrue((self.p / "ok.py").exists())
        info = webview.projects_info(None)
        self.assertEqual([(x["name"], x["milestones"]) for x in info["archived"]], [("demo", 1)])
        self.assertEqual(self.post("/api/start")[0], 404)
        self.assertEqual(self.post("/api/project-archive", on=False)[0], 200)
        self.assertEqual(sorted(self.names()), ["demo", "other"])

    def test_the_scores_still_count(self):
        self.plan([task("M1.T1")], worker_score={"by": "Claude", "workers": [{"model": "m", "score": 8}]})
        self.post("/api/project-archive", on=True)
        self.assertEqual(webview.worker_scores()["m"]["avg"], 8)

    def test_a_run_takes_it_out_again(self):
        self.post("/api/project-archive", on=True)
        webview.register_project(self.p)
        self.assertEqual(sorted(self.names()), ["demo", "other"])
        self.assertEqual(len(json.loads(webview.PROJECTS_FILE.read_text(encoding="utf-8"))["projects"]), 2)

    def test_an_archived_project_can_be_removed(self):
        self.post("/api/project-archive", on=True)
        self.assertEqual(self.post("/api/project-remove", files=False)[0], 200)
        self.assertEqual(self.names(archived=True), ["other"])

    def test_not_while_it_runs(self):
        with mock.patch.object(webview, "project_running", return_value=True):
            self.assertEqual(self.post("/api/project-archive", on=True)[0], 409)
        self.assertIn("demo", self.names())


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Sheet(unittest.TestCase):
    def html(self, d):
        page = check.page_script((check.ROOT / "webview.py").read_text(encoding="utf-8"))
        part = page.split("let fcT = null;", 1)[1].split("async function finishOpen", 1)[0]
        line = lambda start: next(l for l in page.splitlines() if l.startswith(start))
        code = "\n".join([line("function esc("), line("const cnt ="), line("const gOpt ="), line("const FCV ="), part,
                          f"console.log(finishHtml({json.dumps(d)}));"])
        r = subprocess.run([shutil.which("node"), "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_what_it_shows(self):
        base = {"name": "demo", "running": False, "finished": None, "test": "python ok.py", "check": None, "judge_only": False}
        h = self.html(base)
        self.assertIn('data-r="start"', h)
        self.assertNotIn('data-r="again"', h)
        evil = "<img src=x onerror=alert(1)>"
        c = {"status": "done", "verdict": "no", "summary": evil, "by": evil, "stale": True, "now": 1, "started": 1,
             "test": {"status": "failed", "number": 3, "command": evil, "out": evil, "seconds": 600, "changed": [evil]},
             "facts": [{"key": "a", "level": "warn", "text": evil, "items": [evil]}],
             "points": [{"point": evil, "status": "missing", "note": evil, "wish": f'"{evil}'}]}
        h = self.html({**base, "finished": {"at": 1, "reason": evil, "planner": "x"}, "check": c})
        self.assertNotIn("<img", h)
        self.assertNotIn('title=""', h)
        for part in ("Projektet er ikke færdigt", "fejlede · 10 min", 'data-fw="0"', 'data-r="again"', "forældet"):
            self.assertIn(part, h)

    def test_while_it_works_it_can_only_be_stopped(self):
        h = self.html({"running": False, "finished": None, "test": "t", "check": {"status": "working", "step": "test", "testing": "t", "test_at": 10, "started": 1, "now": 70}})
        self.assertIn("60 s", h)
        self.assertEqual(h.count('class="gopt"'), 1)


if __name__ == "__main__":
    unittest.main()
