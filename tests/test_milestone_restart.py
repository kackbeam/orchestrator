import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import milestone_restart as mr


def task(i, **kw):
    return {"id": f"M1.T{i}", "title": f"t{i}", "prompt": "p", "files": [], "test": "x", "done_when": "d", **kw}


class RestartTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = Path(self.tmp.name)
        self.git("init", "-q")
        for k, v in (("user.name", "t"), ("user.email", "t@example.com"), ("core.autocrlf", "false")):
            self.git("config", k, v)
        (self.p / ".orch").mkdir()
        self.write("keep.txt", "old")
        self.write("gone.txt", "was here")
        self.plan([])
        self.commit("start")
        self.base = self.git("rev-parse", "HEAD")
        self.write("keep.txt", "new")
        self.write("sub/added.txt", "added")
        (self.p / "gone.txt").unlink()
        self.commit("M1.T1: t1")
        self.tasks = [task(1, status="done", attempts=2, usd=0.5, result="r", worker="cloud", escalated=True),
                      task(2, status="failed", attempts=3, split_into=["M1.T2a"]),
                      task("2a", status="pending", attempts=1, in_progress=True)]
        self.plan(self.tasks, base=self.base)

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *a):
        return subprocess.run(["git", "-C", str(self.p), *a], capture_output=True, text=True, check=True).stdout.strip()

    def write(self, name, text):
        f = self.p / name
        f.parent.mkdir(exist_ok=True)
        f.write_text(text)

    def commit(self, msg):
        self.git("add", "-A")
        self.git("commit", "-qm", msg)

    def plan(self, tasks, status="approved", **kw):
        d = {"goal": "g", "milestones": [{"title": "M1: x", "status": status, "tasks": tasks, **kw}] if tasks else []}
        (self.p / ".orch/plan.json").write_text(json.dumps(d))

    def read(self):
        return json.loads((self.p / ".orch/plan.json").read_text(encoding="utf-8"))["milestones"][-1]

    def test_rollback_restores_files_without_rewriting_history(self):
        head = self.git("rev-parse", "HEAD")
        self.write("half.txt", "unfinished")
        r = mr.restart(self.p, True, 1)
        self.assertTrue(r["stashed"] and r["committed"])
        self.assertEqual((self.p / "keep.txt").read_text(), "old")
        self.assertTrue((self.p / "gone.txt").exists())
        self.assertFalse((self.p / "sub/added.txt").exists())
        self.assertFalse((self.p / "half.txt").exists())
        self.assertEqual(self.git("rev-parse", "HEAD^"), head)      # the old work is still in the history
        self.assertIn("half.txt", self.git("stash", "show", "--include-untracked", "--name-only"))
        self.assertFalse(mr.is_dirty(self.p))
        self.assertNotIn("base", self.read())

    def test_tasks_are_as_approved(self):
        mr.restart(self.p, False)
        m = self.read()
        self.assertEqual([t["id"] for t in m["tasks"]], ["M1.T1", "M1.T2"])
        self.assertEqual(m["tasks"][0], task(1, worker="local", status="pending", attempts=0))
        self.assertEqual(m["restarts"][0]["usd"], 0.5)

    def test_keep_leaves_files_and_start_point(self):
        head = self.git("rev-parse", "HEAD")
        self.write("half.txt", "unfinished")
        mr.restart(self.p, False)
        self.assertEqual((self.p / "keep.txt").read_text(), "new")
        self.assertTrue((self.p / "half.txt").exists())
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.read()["base"], self.base)

    def test_finished_milestone_can_run_again(self):
        self.plan(self.tasks, status="done", base=self.base, review={"findings": []}, finished_at=1)
        mr.restart(self.p, False)
        m = self.read()
        self.assertEqual(m["status"], "approved")
        self.assertNotIn("review", m)

    def test_refusals_change_nothing(self):
        before = (self.p / ".orch/plan.json").read_text()
        with self.assertRaises(mr.RestartError):
            mr.restart(self.p, True, 2)                             # the page shows another milestone
        self.plan(self.tasks, base="0" * 40)
        with self.assertRaises(mr.RestartError):
            mr.restart(self.p, True)
        self.assertEqual((self.p / "keep.txt").read_text(), "new")
        self.plan(self.tasks, base=self.base)
        self.assertEqual((self.p / ".orch/plan.json").read_text(), before)
        self.plan(self.tasks, status="proposed")
        with self.assertRaises(mr.RestartError):
            mr.restart(self.p, False)

    def test_info_lists_the_users_own_commits(self):
        self.write("mine.txt", "x")
        self.commit("My own change")
        i = mr.info(self.p)
        self.assertEqual((i["commits"], i["foreign"], i["files"], i["can_rollback"]), (1, ["My own change"], 4, True))


if __name__ == "__main__":
    unittest.main()
