"""Roll back several milestones, delete a project and delete a task."""
import json, subprocess, sys, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import milestone_restart as mr
import orchestrator as o
import project_delete as pd
import webview


class Repo(unittest.TestCase):
    """Three finished milestones, one commit each, and M4 proposed. The first number is M2 (offset 1)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.p = self.root / "demo"
        (self.p / ".orch" / "logs").mkdir(parents=True)
        self.git("init", "-q")
        for k, v in (("user.name", "t"), ("user.email", "t@example.invalid"), ("core.autocrlf", "false")):
            self.git("config", k, v)
        self.write("app.txt", "0")
        self.commit("start")
        ms, self.bases = [], {}
        for n in (2, 3, 4):
            self.bases[n] = self.git("rev-parse", "HEAD")
            self.write("app.txt", str(n))
            self.write(f"m{n}.txt", "x")
            self.commit(f"M{n}.T1: arbejde")
            ms.append({"title": f"M{n}: del {n}", "status": "done", "base": self.bases[n], "finished_at": 5, "tasks": [
                {"id": f"M{n}.T1", "title": "t", "prompt": "p", "test": "x", "status": "done", "attempts": 1, "usd": 0.5}]})
        ms.append({"title": "M5: forslag", "status": "proposed", "tasks": [{"id": "M5.T1", "status": "pending"}]})
        goal = "Mål\n\n## Ønsker tilføjet undervejs\n- et (planlagt i M2)\n- to (planlagt i M3)\n- tre (planlagt i M4)\n"
        self.save({"goal": goal, "offset": 1, "milestones": ms})
        self.wishes([{"id": str(n), "text": "w", "status": "done", "milestone": f"M{n}", "done_at": 1} for n in (2, 3, 4)])

    def git(self, *a):
        return subprocess.run(["git", "-C", str(self.p), *a], capture_output=True, text=True, check=True).stdout.strip()

    def write(self, name, text):
        (self.p / name).write_text(text, encoding="utf-8")

    def commit(self, msg):
        self.git("add", "-A", "--", ".", ":(exclude).orch")
        self.git("commit", "-qm", msg)

    def save(self, plan):
        (self.p / ".orch/plan.json").write_text(json.dumps(plan), encoding="utf-8")

    def plan(self):
        return json.loads((self.p / ".orch/plan.json").read_text(encoding="utf-8"))

    def wishes(self, lst=None):
        f = self.p / ".orch/WISHES.json"
        if lst is not None:
            f.write_text(json.dumps(lst), encoding="utf-8")
        return {x["id"]: (x["status"], x.get("milestone")) for x in json.loads(f.read_text(encoding="utf-8"))}


class Rollback(Repo):
    def test_two_milestones_back_and_run_again(self):
        head = self.git("rev-parse", "HEAD")
        i = mr.info(self.p, 3)
        self.assertEqual((i["newest"], [x["number"] for x in i["removed"]], i["commits"], i["foreign_count"]), (5, [4, 5], 2, 0))
        r = mr.restart(self.p, True, 3, 5)
        self.assertEqual((r["removed"], r["tasks"], r["committed"]), (2, 1, True))
        self.assertEqual((self.p / "app.txt").read_text(), "2")
        self.assertEqual([(self.p / f"m{n}.txt").exists() for n in (2, 3, 4)], [True, False, False])
        self.assertEqual(self.git("rev-parse", "HEAD^"), head)          # the old work is still in the history
        p = self.plan()
        self.assertEqual([(m["title"], m["status"]) for m in p["milestones"]], [("M2: del 2", "done"), ("M3: del 3", "approved")])
        self.assertEqual(p["milestones"][1]["tasks"][0]["status"], "pending")
        self.assertNotIn("base", p["milestones"][1])
        self.assertEqual(p["rollbacks"][0]["removed"], ["M4: del 4", "M5: forslag"])
        self.assertEqual(p["rollbacks"][0]["usd"], 0.5)
        self.assertEqual(self.wishes(), {"2": ("done", "M2"), "3": ("planned", "M3"), "4": ("waiting", None)})
        self.assertIn("to (planlagt i M3)", p["goal"])
        self.assertNotIn("M4", p["goal"])
        kept = list((self.p / ".orch/logs").glob("plan-before-rollback-M3-*.json"))
        self.assertEqual(len(json.loads(kept[0].read_text(encoding="utf-8"))["milestones"]), 4)
        # a second time: the rollback's own commit is not counted as the user's work
        self.assertEqual(mr.info(self.p, 2)["foreign_count"], 0)

    def test_plan_it_again_from_the_first(self):
        mr.restart(self.p, True, 2, 5, replan=True)
        p = self.plan()
        self.assertEqual((p["milestones"], (self.p / "app.txt").read_text()), ([], "0"))
        self.assertNotIn("planlagt i", p["goal"])
        self.assertEqual({s for s, _ in self.wishes().values()}, {"waiting"})
        self.assertIsNone(o.State.current(SimpleNamespace(data=p)) if hasattr(o, "State") else None)

    def test_refused_without_changing_anything(self):
        before, head = self.plan(), self.git("rev-parse", "HEAD")
        for args in ((True, 3, 4), (False, 3, 5), (True, 9, 5), (True, 1, 5), (True, 5, 5), (True, "x", 5)):
            with self.assertRaises(mr.RestartError, msg=args):
                mr.restart(self.p, *args)
        self.git("checkout", "-q", "--orphan", "andet")       # the start point is not in this history
        self.git("commit", "-qm", "ny historik")
        head2 = self.git("rev-parse", "HEAD")
        with self.assertRaises(mr.RestartError):
            mr.restart(self.p, True, 3, 5)
        self.assertEqual((self.plan(), self.git("rev-parse", "HEAD")), (before, head2))
        self.assertNotEqual(head, head2)

    def test_project_that_ignores_orch(self):
        self.write(".gitignore", ".orch/\n")
        r = mr.restart(self.p, True, 3, 5)
        self.assertTrue(r["stashed"] and r["committed"])
        self.assertEqual(len(self.plan()["milestones"]), 2)

    def test_your_own_commits_are_shown(self):
        self.write("mine.txt", "x")
        self.commit("Min egen ændring")
        self.assertEqual(mr.info(self.p, 2)["foreign"], ["Min egen ændring"])

    def test_the_web_answer(self):
        with mock.patch.object(webview, "launch_run") as run, mock.patch.object(webview, "projects", return_value=[]), \
                mock.patch.object(webview, "project_running", return_value=False):
            orch = self.p / ".orch"
            self.assertEqual(webview.restart_milestone(orch, {"number": 3, "newest": 4, "rollback": True})[0], 409)
            self.assertEqual(webview.restart_milestone(orch, {"number": 3, "newest": 5, "rollback": False})[0], 409)
            run.assert_not_called()
            code, r = webview.restart_milestone(orch, {"number": 3, "newest": 5, "rollback": True, "replan": True})
        self.assertEqual((code, r["removed"], r["started"], len(self.plan()["milestones"])), (200, 3, True, 1))


class DeleteTask(Repo):
    def setUp(self):
        super().setUp()
        d = self.plan()
        d["milestones"][-1] = {"title": "M5: x", "status": "approved", "tasks": [
            {"id": f"M5.T{i}", "title": str(i), "status": s} for i, s in ((1, "done"), (2, "pending"), (3, "pending"))]}
        self.save(d)
        self.orch = self.p / ".orch"

    def ids(self):
        return [t["id"] for t in self.plan()["milestones"][-1]["tasks"]]

    def delete(self, tid, running=False):
        with mock.patch.object(webview, "project_running", return_value=running):
            return webview.delete_task(self.orch, {"id": tid})

    def test_stopped_project(self):
        self.assertEqual(self.delete("M5.T2"), (200, {"ok": True, "later": False}))
        self.assertEqual(self.ids(), ["M5.T1", "M5.T3"])
        self.assertEqual([self.delete(i)[0] for i in ("M5.T1", "M2.T1", "")], [409, 404, 404])
        self.delete("M5.T3")
        self.assertEqual(self.ids(), ["M5.T1"])

    def test_the_only_task_stays(self):
        d = self.plan()
        d["milestones"][-1]["tasks"] = d["milestones"][-1]["tasks"][1:]
        self.save(d)
        self.assertEqual(self.delete("M5.T2", running=True)[0], 200)
        self.assertEqual(self.delete("M5.T3", running=True)[0], 409)      # the other one is already on its way out

    def test_running_project_does_it_between_tasks(self):
        self.assertTrue(self.delete("M5.T2", running=True)[1]["later"])
        self.assertEqual(self.ids(), ["M5.T1", "M5.T2", "M5.T3"])         # the run owns plan.json
        self.assertEqual(webview.project_state(self.orch)["deleting"], ["M5.T2"])
        self.assertNotIn("DELETE_TASKS", self.git("status", "--porcelain", "-uall"))
        data = self.plan()
        st = SimpleNamespace(dir=self.orch, data=data, save=mock.Mock())
        with mock.patch.object(o, "say"):
            o.delete_tasks(st, data["milestones"][-1])
            o.delete_tasks(st, data["milestones"][-1])
        self.assertEqual([t["id"] for t in data["milestones"][-1]["tasks"]], ["M5.T1", "M5.T3"])
        st.save.assert_called_once()
        self.assertFalse((self.orch / "DELETE_TASKS.json").exists())

    def test_the_run_loop(self):
        """A deleted task is not run, one added by a split is, and one left pending is not run again and again."""
        data = self.plan()
        m = data["milestones"][-1]
        ran = []

        class Stop(Exception):
            pass

        def execute(st, planner, m, t):
            ran.append(t["id"])
            if t["id"] == "M5.T2":
                m["tasks"].insert(2, {"id": "M5.T2a", "title": "del", "status": "pending"})
                (self.orch / "DELETE_TASKS.json").write_text('["M5.T3"]', encoding="utf-8")
        st = SimpleNamespace(dir=self.orch, proj=self.p, data=data, save=lambda: None, current=lambda: m)
        with mock.patch.object(o, "execute_task", side_effect=execute), mock.patch.object(o, "say"), \
                mock.patch.object(o, "dirty", return_value=[]), mock.patch.object(o, "check_pause", return_value=False), \
                mock.patch.object(o, "check_reload"), mock.patch.object(o, "import_scores"), \
                mock.patch.object(o, "review_milestone", side_effect=Stop):
            with self.assertRaises(Stop):
                o.cmd_run(st, None)
        self.assertEqual(ran, ["M5.T2", "M5.T2a"])


class DeleteProject(Repo):
    def setUp(self):
        super().setUp()
        self.other = self.root / "other"
        (self.other / ".orch").mkdir(parents=True)
        (self.other / ".orch/plan.json").write_text("{}", encoding="utf-8")
        for k in ("PROJECTS_FILE", "QUEUE_FILE", "LINE_FILE"):
            p = mock.patch.object(webview, k, self.root / f"{k}.json")
            p.start()
            self.addCleanup(p.stop)
        for d in (self.p, self.other):
            webview.register_project(d)
        self.id = webview.project_id(self.p)
        self.handler = type("H", (), {"orch": self.p / ".orch", "orch_default": self.p / ".orch"})()

    def names(self):
        return [d.name for _, d in webview.projects()]

    def test_only_from_the_list(self):
        webview.line_edit(self.id, "add")
        webview.QUEUE_FILE.write_text(json.dumps({"id": self.id, "after": str(self.other), "paused_by_queue": True}), encoding="utf-8")
        (self.other / ".orch/PAUSE").write_text("")
        with mock.patch.object(pd, "recycle") as bin_:
            self.assertEqual(webview.remove_project(self.handler, self.id, False)[0], 200)
        bin_.assert_not_called()
        self.assertEqual(self.names(), ["other"])
        self.assertTrue((self.p / "app.txt").exists())
        self.assertEqual((webview.line_read()["ids"], webview.QUEUE_FILE.exists()), ([], False))
        self.assertFalse((self.other / ".orch/PAUSE").exists())
        self.assertIsNone(type(self.handler).orch_default)
        webview.register_project(self.p)      # running it again brings it back
        self.assertEqual(sorted(self.names()), ["demo", "other"])

    def test_with_the_folder(self):
        with mock.patch.object(pd, "recycle", side_effect=pd.DeleteError("i brug")):
            self.assertEqual(webview.remove_project(self.handler, self.id, True), (409, {"error": "i brug"}))
        self.assertIn("demo", self.names())   # nothing happened, so it is still listed
        with mock.patch.object(pd, "recycle") as bin_:
            self.assertEqual(webview.remove_project(self.handler, self.id, True)[0], 200)
        bin_.assert_called_once_with(self.p)

    def test_a_running_or_unknown_project_is_left_alone(self):
        with mock.patch.object(webview, "project_running", return_value=True), mock.patch.object(pd, "recycle") as bin_:
            self.assertEqual(webview.remove_project(self.handler, self.id, True)[0], 409)
            self.assertEqual(webview.remove_project(self.handler, "nope", True)[0], 404)
        bin_.assert_not_called()

    def test_folders_that_are_never_deleted(self):
        for f in (Path(self.p.anchor), Path.home(), Path.home().parent, Path.home() / "Desktop", pd.HERE, pd.HERE.parent,
                  pd.HERE / "bench"):
            self.assertTrue(pd.why_not(f), f)
        self.assertIn("other", pd.why_not(self.root, [self.other]))
        self.assertEqual(pd.why_not(self.p, [self.other]), "")
        self.assertEqual(pd.why_not(self.root / "de", [self.p]), "")     # "de" is not a parent of "demo"

    def test_info(self):
        self.write("new.txt", "abc")
        i = pd.info(self.p, [self.other])
        self.assertEqual((i["uncommitted"], i["remote"], i["unpushed"], i["why_not"], i["more"]), (1, False, 0, "", False))
        self.assertGreater(i["files"], 5)

    def test_recycle_reports_failure(self):
        for done in (SimpleNamespace(returncode=1, stdout="(Windows-fejl 32)", stderr=""),
                     SimpleNamespace(returncode=0, stdout="", stderr="")):       # said yes, but the folder is still there
            with mock.patch.object(pd.subprocess, "run", return_value=done), mock.patch.object(pd.os, "name", "nt"), \
                    self.assertRaises(pd.DeleteError):
                pd.recycle(str(self.p))


if __name__ == "__main__":
    unittest.main()
