"""➕ Tilføj projekt: a folder on the PC or one of the user's own GitHub repositories."""
import json, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import project_add as pa
import webview


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(t.cleanup)
        self.root = Path(t.name).resolve()
        self.p = self.root / "demo"
        self.p.mkdir()
        (self.p / "app.py").write_text("print(1)\n", encoding="utf-8")
        env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
               "GIT_COMMITTER_EMAIL": "t@example.invalid"}
        for m in (mock.patch.dict("os.environ", env), mock.patch.object(webview, "PROJECTS_FILE", self.root / "projects.json"),
                  mock.patch.dict(pa._JOB, clear=True)):
            m.start()
            self.addCleanup(m.stop)

    def git(self, *a):
        return subprocess.run(["git", "-C", str(self.p), *a], capture_output=True, text=True, check=True).stdout.strip()

    def repo(self):
        self.git("init", "-q", "-b", "main")
        self.git("add", "-A")
        self.git("commit", "-qm", "start")

    def add(self, goal="Lav noget", path=None):
        return pa.add(str(path or self.p), goal, [d for _, d in webview.projects()], webview.register_project)

    def listed(self):
        return [d.name for _, d in webview.projects()]


class FolderTest(Base):
    def test_plain_folder_becomes_a_git_project(self):
        (self.p / ".env").write_text("KEY=1")
        (self.p / "node_modules").mkdir()
        (self.p / "node_modules/x.js").write_text("x")
        self.add("Mål æøå\r\nto")
        self.assertEqual(self.git("ls-files").splitlines(), [".gitignore", ".orch/plan.json", "app.py"])
        self.assertEqual(self.git("status", "--porcelain"), "")
        plan = json.loads((self.p / ".orch/plan.json").read_text(encoding="utf-8"))
        self.assertEqual(plan, {"goal": "Mål æøå\nto", "offset": 0, "milestones": []})
        self.assertEqual(self.listed(), ["demo"])

    def test_the_users_own_changes_are_not_committed(self):
        self.repo()
        (self.p / "app.py").write_text("print(2)\n", encoding="utf-8")
        (self.p / "staged.txt").write_text("x")
        self.git("add", "staged.txt")
        self.add()
        self.assertEqual(self.git("show", "--name-only", "--format=", "HEAD").splitlines(), [".gitignore", ".orch/plan.json"])
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "staged.txt")
        self.assertEqual(self.git("diff", "--name-only"), "app.py")

    def test_a_project_that_ignores_the_plan(self):
        (self.p / ".gitignore").write_text(".orch/\n")
        self.repo()
        self.add()
        self.assertEqual(self.listed(), ["demo"])
        self.assertNotIn(".orch/plan.json", self.git("ls-files"))

    def test_a_folder_with_a_plan_is_only_listed(self):
        (self.p / ".orch").mkdir()
        text = '{"goal": "g", "offset": 2, "milestones": [{"title": "a"}]}'
        (self.p / ".orch/plan.json").write_text(text)
        self.assertEqual(pa.check(str(self.p))["milestones"], 3)
        self.add(goal="")
        self.assertEqual((self.p / ".orch/plan.json").read_text(), text)
        self.assertFalse((self.p / ".git").exists())
        self.assertTrue(pa.check(str(self.p), [self.p])["listed"])
        (self.p / ".orch/plan.json").write_text("{")
        self.assertRaises(pa.Problem, pa.check, str(self.p))

    def test_left_as_it_was_when_it_fails(self):
        with self.assertRaisesRegex(pa.Problem, "hvad der skal laves"):
            self.add("  ")
        with mock.patch.object(pa, "FILES_MAX", 1), self.assertRaisesRegex(pa.Problem, "for meget"):
            self.add()
        self.assertEqual([x.name for x in self.p.iterdir()], ["app.py"])
        self.repo()
        real = pa.git
        fail = lambda proj, *a, **k: real(proj, *a, **k) if a[0] != "commit" else (_ for _ in ()).throw(pa.Problem("nej"))
        with mock.patch.object(pa, "git", fail), self.assertRaisesRegex(pa.Problem, "nej"):
            self.add()
        self.assertEqual(sorted(x.name for x in self.p.iterdir()), [".git", "app.py"])
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(self.listed(), [])

    def test_folders_that_cannot_be_a_project(self):
        self.repo()
        sub = self.p / "sub"
        sub.mkdir()
        for bad in ("", None, "relative", str(self.root / "missing"), str(self.p / "app.py"), str(Path.home()), pa.HERE.anchor,
                    str(pa.HERE), str(pa.HERE.parent), str(sub)):
            with self.subTest(bad), self.assertRaises(pa.Problem):
                pa.check(bad)
        with self.assertRaisesRegex(pa.Problem, "demo"):
            pa.check(str(self.root), [self.p])
        with self.assertRaisesRegex(pa.Problem, "andet git-projekt"):      # a folder full of projects
            self.add(path=self.root)
        self.assertFalse((self.root / ".git").exists())
        self.add()
        (sub / ".git").mkdir()
        with self.assertRaisesRegex(pa.Problem, "inde i projektet demo"):
            pa.check(str(sub))


class GitHubTest(Base):
    def setUp(self):
        super().setUp()
        rows = [{"nameWithOwner": "me/old", "description": None, "isPrivate": True, "isArchived": True, "pushedAt": "2025-01-01T00:00:00Z"},
                {"nameWithOwner": "me/New.App", "description": "d", "isPrivate": False, "isArchived": False, "pushedAt": "2026-01-01T00:00:00Z"}]
        self.answer = SimpleNamespace(returncode=0, stdout=json.dumps(rows), stderr="")
        self.cmd = None

        def gh(*a, timeout=60):
            return self.answer if timeout else self.cmd
        p = mock.patch.object(pa, "gh", gh)
        p.start()
        self.addCleanup(p.stop)

    def remote(self, url):
        self.git("init", "-q")
        self.git("remote", "add", "origin", url)

    def wait(self):
        for _ in range(200):
            if pa.job()["state"] != "working":
                return pa.job()
            time.sleep(0.05)
        self.fail("still working")

    def test_list(self):
        self.assertEqual([r["repo"] for r in pa.repos()], ["me/New.App", "me/old"])
        self.answer = SimpleNamespace(returncode=4, stdout="", stderr="")
        self.assertRaisesRegex(pa.Problem, "gh auth login", pa.repos)

    def test_knows_which_are_on_the_pc(self):
        self.remote("https://github.com/Me/new.app.git")
        self.assertEqual(pa.github_name(self.p), "Me/new.app")
        self.assertEqual(pa.on_pc([], [self.root, self.root / "missing"]), {"me/new.app": str(self.p)})
        self.git("remote", "set-url", "origin", "git@github.com:me/old")
        self.assertEqual(pa.github_name(self.p), "me/old")
        self.git("remote", "set-url", "origin", "https://example.com/me/old.git")
        self.assertEqual(pa.github_name(self.p), "")
        handler = SimpleNamespace(orch_default=None)
        code, out = webview.project_add_info(handler, "/api/project-add/github")
        self.assertEqual((code, [r["listed"] for r in out["repos"]]), (200, [False, False]))

    def test_download(self):
        code = "import os,sys; os.mkdir(sys.argv[1]); sys.stderr.write('Receiving objects:  42% (1/2)\\r')"
        self.cmd = [sys.executable, "-c", code, str(self.root / "New.App")]
        pa.clone("me/New.App", str(self.root))
        j = self.wait()
        self.assertEqual((j["state"], j["pct"], j["path"]), ("done", 42, str(self.root / "New.App")))
        with self.assertRaisesRegex(pa.Problem, "noget andet"):     # a folder that is not a copy of it
            pa.clone("me/New.App", str(self.root))

    def test_failed_download_and_foreign_repository(self):
        self.cmd = [sys.executable, "-c", "import sys; sys.exit('Cloning\\nfatal: no network')"]
        pa.clone("me/old", str(self.root))
        self.assertIn("fatal: no network", self.wait()["message"])
        for bad in ("you/app", "me/old/..", "--x/y", "", None):
            with self.subTest(bad), self.assertRaisesRegex(pa.Problem, "egne repositories"):
                pa.clone(bad, str(self.root))


class ApiTest(Base):
    def test_check_and_add(self):
        h = SimpleNamespace(orch_default=None)
        code, d = webview.project_add_post(h, "/api/project-add/check", {"path": str(self.p)})
        self.assertEqual((code, d["plan"], d["git"], d["listed"]), (200, False, False, False))
        self.assertEqual(webview.project_add_post(h, "/api/project-add", {"path": str(self.p)})[0], 400)
        code, d = webview.project_add_post(h, "/api/project-add", {"path": str(self.p), "goal": "g"})
        self.assertEqual((code, d["id"]), (200, webview.project_id(self.p)))
        self.assertEqual(self.listed(), ["demo"])
        self.assertTrue(webview.project_add_post(h, "/api/project-add/check", {"path": str(self.p)})[1]["listed"])


if __name__ == "__main__":
    unittest.main()
