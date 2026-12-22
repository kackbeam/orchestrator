"""🔍 Review og vis: a project changed outside the orchestrator since its last run must be reviewed before it starts."""
import json, os, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import orchestrator as orch
import outside_work as ow
import webview

RUN_END = int(time.time()) - 5000
ANSWER = {"summary": "Login er bygget om.", "milestone": {"verdict": "ok", "note": ""},
          "tasks": [{"id": "M2.T2", "verdict": "adjust", "note": "Brug den nye login.py."},
                    {"id": "M9.T9", "verdict": "drop", "note": "findes ikke"}],
          "earlier": [{"milestone": "M1", "problem": "Forsiden mangler."}]}


class OutsideWork(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.proj = self.root / "alpha"
        self.dir = self.proj / ".orch"
        (self.dir / "logs").mkdir(parents=True)
        plan = {"goal": "En app", "milestones": [
            {"title": "Start", "status": "done", "tasks": [{"id": "M1.T1", "title": "Forside", "status": "done"}]},
            {"title": "Login", "rationale": "Brugere", "status": "approved", "tasks": [
                {"id": "M2.T1", "title": "Side", "status": "done"},
                {"id": "M2.T2", "title": "Kode", "status": "pending", "prompt": "Lav koden", "files": ["login.py"], "test": "python t.py", "done_when": "grøn"},
                {"id": "M2.T3", "title": "Tekst", "status": "pending", "prompt": "Skriv", "files": [], "test": "", "done_when": "ok"}]}]}
        (self.dir / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
        (self.proj / ".gitignore").write_text(".orch/logs/\n", encoding="utf-8")
        self.git("init", "-q")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "t")
        self.commit("M2.T1: Side", RUN_END - 60, "login.py", "old = 1\n")
        self.log(RUN_END)
        for target, name, new in ((webview, "PROJECTS_FILE", self.root / "projects.json"), (webview, "QUEUE_FILE", self.root / "q.json"),
                                  (webview, "LINE_FILE", self.root / "line.json"), (webview, "launch_run", mock.Mock()),
                                  (webview, "ask_planner", mock.Mock()), (webview, "OUTSIDE_TTL", -1),
                                  (orch, "say", mock.Mock()), (orch, "DeepSeekPlanner", mock.Mock())):
            p = mock.patch.object(target, name, new)
            p.start()
            self.addCleanup(p.stop)
        webview.PROJECTS_FILE.write_text(json.dumps({"projects": [{"path": str(self.proj)}]}), encoding="utf-8")
        self.pid = webview.project_id(self.proj)

    def git(self, *args, at=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        if at:
            env.update(GIT_COMMITTER_DATE=f"@{at} +0100", GIT_AUTHOR_DATE=f"@{at} +0100")
        return subprocess.run(["git", "-C", str(self.proj), *args], check=True, capture_output=True, text=True, env=env).stdout.strip()

    def commit(self, subject, at, name="login.py", text="new = 2\n"):
        (self.proj / name).write_text(text, encoding="utf-8")
        os.utime(self.proj / name, (at, at))
        self.git("add", "-A", at=at)
        self.git("commit", "-q", "-m", subject, at=at)

    def log(self, at, name="logs/orchestrator.log"):
        (self.dir / name).write_text("x", encoding="utf-8")
        os.utime(self.dir / name, (at, at))

    def post(self, path, **body):
        out = SimpleNamespace(orch=None, _send=lambda code, data, **kw: (code, data))
        return webview._route_projects(out, path, {"id": self.pid, **body})

    def row(self):
        return webview.projects_info(None)["projects"][0]["outside"]

    def review(self, **kw):
        st = orch.State(self.proj)
        with mock.patch.object(orch, "pcall", **kw) as m:
            orch.cmd_outside_review(st, "deepseek")
        return m

    # ------------------------------------------------------------ what counts as outside work
    def test_nothing_changed(self):
        self.assertIsNone(ow.outside(self.proj))
        self.assertIsNone(self.row())
        self.assertEqual(self.post("/api/start")[0], 200)

    def test_a_project_that_never_ran(self):
        (self.dir / "logs" / "orchestrator.log").unlink()
        self.commit("Ny", RUN_END + 60)
        self.assertIsNone(ow.outside(self.proj))

    def test_commit_after_the_run_also_one_named_like_a_task(self):
        self.commit("M2.T2: Kode", RUN_END + 60)
        self.commit("Ret fejl", RUN_END + 70, text="new = 3\n")
        self.assertEqual([c["subject"] for c in ow.outside(self.proj)["commits"]], ["M2.T2: Kode", "Ret fejl"])

    def test_old_commit_pulled_in_after_the_run(self):
        self.git("checkout", "-q", "-b", "side", at=RUN_END - 50)
        self.commit("Fra en anden pc", RUN_END - 40)
        self.git("checkout", "-q", "-", at=RUN_END - 30)
        self.assertIsNone(ow.outside(self.proj))
        self.git("merge", "-q", "--ff-only", "side", at=RUN_END + 60)
        self.assertEqual(len(ow.outside(self.proj)["commits"]), 1)

    def test_reset_to_an_older_commit(self):
        self.commit("M2.T1: mere", RUN_END - 30)
        self.git("reset", "-q", "--hard", "HEAD~1", at=RUN_END + 60)
        self.assertTrue(ow.outside(self.proj)["moved"])

    def test_the_pages_own_restart_commit_does_not_count(self):
        self.commit("M2 startet forfra: filerne er rullet tilbage til 1234", RUN_END + 60)
        self.assertIsNone(ow.outside(self.proj))

    def test_uncommitted_files(self):
        for name, at in (("half.py", RUN_END), ("ny mappe/æ.py", RUN_END + 60)):
            (self.proj / name).parent.mkdir(exist_ok=True)
            (self.proj / name).write_text("x", encoding="utf-8")
            os.utime(self.proj / name, (at, at))
        self.assertEqual(ow.outside(self.proj)["files"], ["ny mappe/æ.py"])       # half.py is the run's own

    def test_worker_files_after_the_last_log_line_are_the_runs_own(self):
        (self.proj / "half.py").write_text("x", encoding="utf-8")
        os.utime(self.proj / "half.py", (RUN_END + 600, RUN_END + 600))
        self.assertTrue(ow.outside(self.proj))
        self.log(RUN_END + 601, "logs/M2.T2-1.events.jsonl")
        self.assertIsNone(ow.outside(self.proj))
        self.log(RUN_END, "logs/M2.T2-1.events.jsonl")
        self.log(RUN_END + 602, "STOPPED.json")
        self.assertIsNone(ow.outside(self.proj))

    # ------------------------------------------------------------ the lock and the review
    def test_from_lock_to_start(self):
        self.commit("Nyt login", RUN_END + 60, text="brand_new = 2\n")
        self.assertEqual(self.row(), {"commits": 1, "files": 0, "status": "needed"})
        for path, body in (("/api/start", {}), ("/api/start", {"parallel": True}), ("/api/line", {"action": "add"})):
            code, out = self.post(path, **body)
            self.assertEqual((code, out["review"]), (409, True))
        code, out = self.post("/api/project-review")
        self.assertEqual((code, out["status"], out["commits"][0]["subject"]), (200, "working", "Nyt login"))
        webview.ask_planner.assert_called_once_with(self.dir, "--outside-review")
        self.assertEqual((self.post("/api/project-review")[0], self.post("/api/start")[0]), (409, 409))      # still working
        user = self.review(return_value=ANSWER).call_args[0][3]
        for part in ("Nyt login", "+brand_new = 2", "Lav koden", "M1: Start"):
            self.assertIn(part, user)
        r = webview.outside_info(self.proj)["review"]
        self.assertEqual([(t["id"], t["verdict"]) for t in r["tasks"]], [("M2.T2", "adjust"), ("M2.T3", "unknown")])
        self.assertEqual((r["summary"], r["earlier"][0]["milestone"]), ("Login er bygget om.", "M1"))
        self.assertEqual(self.git("status", "--porcelain"), "")       # the review file stays out of git
        self.assertEqual(self.post("/api/start")[0], 200)
        webview.launch_run.assert_called_once_with(self.proj)

    def test_new_changes_need_a_new_review(self):
        self.commit("Et", RUN_END + 60)
        self.post("/api/project-review")
        self.review(return_value=ANSWER)
        self.assertEqual(self.row()["status"], "done")
        self.commit("To", RUN_END + 90, text="new = 9\n")
        self.assertEqual(self.row()["status"], "needed")
        self.assertIsNone(webview.outside_info(self.proj)["review"])

    def test_a_failed_review_keeps_the_lock_and_can_be_repeated(self):
        self.commit("Et", RUN_END + 60)
        for kw in ({"side_effect": RuntimeError("ingen forbindelse")}, {"return_value": None}, {"return_value": {}}):
            self.assertEqual(self.post("/api/project-review")[0], 200)
            self.review(**kw)
            self.assertEqual((self.row()["status"], self.post("/api/start")[0]), ("error", 409))

    def test_notes_go_to_the_worker_once(self):
        self.commit("Et", RUN_END + 60)
        self.post("/api/project-review")
        self.assertEqual(self.post("/api/project-review", tips=True)[0], 409)
        self.review(return_value=ANSWER)
        self.assertEqual(self.post("/api/project-review", tips=True)[0], 200)
        self.assertEqual(self.post("/api/project-review", tips=True)[0], 409)
        tips = json.loads((self.dir / "TIPS.json").read_text(encoding="utf-8"))
        self.assertEqual([t["task"] for t in tips], ["M2.T2"])
        self.assertIn("Brug den nye login.py.", tips[0]["text"])
        self.assertEqual(self.row()["status"], "done")

    def test_the_queue_waits_for_the_review(self):
        webview.line_edit(self.pid, "add")
        self.commit("Et", RUN_END + 60)
        self.assertIsNone(webview.run_line())
        self.assertEqual(webview.line_read()["ids"], [self.pid])
        self.post("/api/project-review")
        self.review(return_value=ANSWER)
        self.assertEqual(webview.run_line(), "alpha")

    def test_untracked_files_are_named_but_not_sent(self):
        (self.proj / "keys.env").write_text("TOPSECRET", encoding="utf-8")
        (self.proj / "login.py").write_text("changed = 7\n", encoding="utf-8")
        text = ow.changes_text(self.proj, ow.outside(self.proj))
        self.assertIn("keys.env", text)
        self.assertIn("+changed = 7", text)
        self.assertNotIn("TOPSECRET", text)


if __name__ == "__main__":
    unittest.main()
