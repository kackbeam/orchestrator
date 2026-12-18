"""Tests for orchestrator.py. Run: python -m unittest discover -s tests -v

Only the standard library is used. Git is needed for the guard tests (as for the
orchestrator itself); no models, no network.
"""
import datetime as real_dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.pop("ORCH_CHILD", None)
import orchestrator as o  # noqa: E402
import webview as wv  # noqa: E402


def make_task(**kw):
    d = {"id": "M1.T1", "title": "T", "prompt": "P", "files": ["a.py"],
         "test": "python a.py", "done_when": "D"}
    d.update(kw)
    return d


def git(proj, *args):
    r = subprocess.run(["git", "-C", str(proj), *args], capture_output=True,
                       text=True, encoding="utf-8")
    if r.returncode:
        raise RuntimeError(r.stderr)
    return r.stdout


def make_repo(proj, files):
    proj.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        f = proj / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
    git(proj, "init", "-q")
    git(proj, "config", "user.email", "t@example.com")
    git(proj, "config", "user.name", "t")
    git(proj, "add", "-A")
    git(proj, "commit", "-q", "-m", "start")
    return git(proj, "rev-parse", "HEAD").strip()


class FakePlanner:
    name = "fake"

    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = []

    def call(self, system, user, schema, effort=None):
        self.calls.append(user)
        return self.answers.pop(0)


class HelpersTest(unittest.TestCase):
    def test_norm_path(self):
        self.assertEqual(o.norm_path(' ".\\Src\\a.py" '), "src/a.py")

    def test_test_script_rules(self):
        s = o.test_script("python x.py")
        self.assertTrue(s.startswith("python x.py\n$__ok = $?"))
        self.assertIn("if (-not $__ok) { exit 1 }", s)

    def test_test_script_unwraps_powershell(self):
        s = o.test_script('powershell -NoProfile -Command "python x.py"')
        self.assertTrue(s.startswith("python x.py\n"))
        s = o.test_script("pwsh -Command 'python x.py'")
        self.assertTrue(s.startswith("python x.py\n"))

    def test_push_defaults_match_webview(self):
        self.assertEqual(set(o.PUSH_DEFAULTS["events"]), set(wv.PUSH_DEFAULTS["events"]))
        self.assertIn("budget", o.PUSH_DEFAULTS["events"])


class HttpRetryTest(unittest.TestCase):
    def test_transient_503_is_retried(self):
        calls = {"n": 0}

        def call():
            calls["n"] += 1
            if calls["n"] == 1:
                raise urllib.error.HTTPError("http://x", 503, "busy", {}, None)
            return "ok"

        with mock.patch.object(o, "DEEPSEEK_RETRIES", 3), mock.patch("time.sleep") as sl:
            self.assertEqual(o._http_retry(call), "ok")
        self.assertEqual(calls["n"], 2)
        sl.assert_called_once_with(2.0)

    def test_permanent_401_is_not_retried(self):
        calls = {"n": 0}

        def call():
            calls["n"] += 1
            raise urllib.error.HTTPError("http://x", 401, "no", {}, None)

        with mock.patch("time.sleep"):
            with self.assertRaises(RuntimeError):
                o._http_retry(call)
        self.assertEqual(calls["n"], 1)

    def test_network_error_backs_off(self):
        calls = {"n": 0}

        def call():
            calls["n"] += 1
            if calls["n"] < 3:
                raise urllib.error.URLError("down")
            return "ok"

        with mock.patch.object(o, "DEEPSEEK_RETRIES", 4), mock.patch("time.sleep") as sl:
            self.assertEqual(o._http_retry(call), "ok")
        self.assertEqual([c.args[0] for c in sl.call_args_list], [2.0, 4.0])


class CloudPriceTest(unittest.TestCase):
    def price(self, hour):
        base = real_dt.datetime(2026, 12, 16, hour, 0, 0, tzinfo=real_dt.timezone.utc)  # a Wednesday

        class Fixed(real_dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return base if tz else base.replace(tzinfo=None)

        with mock.patch.object(o.datetime, "datetime", Fixed):
            return o.cloud_price("deepseek-flash", 1_000_000, 0, 1_000_000)

    def test_peak_and_off_peak(self):
        self.assertAlmostEqual(self.price(2), 1.5)    # weekday 01-04 UTC: full price
        self.assertAlmostEqual(self.price(5), 0.75)   # 04-06 UTC: half price
        self.assertAlmostEqual(self.price(8), 1.5)    # weekday 06-10 UTC: full price
        self.assertAlmostEqual(self.price(12), 0.75)  # the rest: half price

    def test_cloud_prices_can_be_overridden(self):
        with mock.patch.dict(os.environ, {"ORCH_CLOUD_PRICES": '{"my": [1, 2, 3], "bad": [1, "x"]}'}):
            p = o._cloud_prices()
        self.assertEqual(p["my"], (1.0, 2.0, 3.0))
        self.assertIn("flash", p)
        self.assertNotIn("bad", p)

    def test_cloud_prices_ignore_bad_json(self):
        with mock.patch.dict(os.environ, {"ORCH_CLOUD_PRICES": "not json"}):
            self.assertIn("flash", o._cloud_prices())


class UserNoteTest(unittest.TestCase):
    def test_user_note_from_file_and_plan(self):
        with tempfile.TemporaryDirectory(prefix="orch_note_") as td:
            d = Path(td) / ".orch"
            d.mkdir()
            st = type("S", (), {"dir": d, "data": {"user_note": "fra plan"}})()
            self.assertIn("fra plan", o.user_note(st))
            (d / "USER_NOTE.txt").write_text("fra fil", encoding="utf-8")
            self.assertIn("fra fil", o.user_note(st))
            self.assertNotIn("fra plan", o.user_note(st))
            (d / "USER_NOTE.txt").unlink()
            st.data = {}
            self.assertEqual(o.user_note(st), "")


class SummarizeTest(unittest.TestCase):
    def test_documentation_is_idempotent(self):
        with tempfile.TemporaryDirectory(prefix="orch_sum_") as td:
            proj = Path(td) / "p"
            make_repo(proj, {"README.md": "x\n"})
            (proj / ".orch").mkdir()
            st = o.State(proj)
            m = {"title": "M1", "rationale": "R", "status": "approved",
                 "tasks": [{"id": "M1.T1", "status": "done", "title": "T", "done_when": "D",
                            "test": "t", "result": "ok"}]}
            st.data = {"goal": "g", "offset": 0, "milestones": [m]}
            st.save()
            s = {"analyse_section": "## M1\nAfsnit", "handover_md": "# Handover\nStatus"}
            fp = FakePlanner([s])
            o.summarize_milestone(st, fp, m)
            self.assertEqual(len(fp.calls), 1)
            self.assertEqual(m["status"], "done")
            txt = (proj / "analyse.md").read_text(encoding="utf-8")
            self.assertEqual(txt.count("## M1\nAfsnit"), 1)
            self.assertTrue((proj / "HANDOVER.md").exists())
            # simulated crash before the commit: reset the commit, keep the files, retry
            git(proj, "reset", "--soft", "HEAD~1")
            m["status"] = "approved"
            st.save()
            o.summarize_milestone(st, fp, m)
            self.assertEqual(len(fp.calls), 1)   # the stored summary is reused
            self.assertEqual((proj / "analyse.md").read_text(encoding="utf-8").count("## M1\nAfsnit"), 1)


class PlanValidationTest(unittest.TestCase):
    def good(self, **kw):
        d = {"goal_complete": False, "title": "M", "rationale": "R",
             "tasks": [make_task(), make_task(id="M1.T2")]}
        d.update(kw)
        return d

    def test_valid_plan(self):
        c, title, rationale, tasks = o.validate_plan(self.good())
        self.assertFalse(c)
        self.assertEqual((title, rationale, len(tasks)), ("M", "R", 2))
        self.assertEqual(tasks[0]["worker"], "local")

    def test_goal_complete(self):
        self.assertTrue(o.validate_plan({"goal_complete": True, "title": "", "rationale": "", "tasks": []})[0])

    def test_missing_prompt_rejected(self):
        with self.assertRaises(ValueError):
            o.validate_plan(self.good(tasks=[make_task(prompt="")]))

    def test_duplicate_id_rejected(self):
        with self.assertRaises(ValueError):
            o.validate_plan(self.good(tasks=[make_task(), make_task()]))

    def test_bad_id_rejected(self):
        with self.assertRaises(ValueError):
            o.validate_plan(self.good(tasks=[make_task(id="X1")]))

    def test_empty_tasks_rejected(self):
        with self.assertRaises(ValueError):
            o.validate_plan(self.good(tasks=[]))

    def test_goal_complete_must_be_bool(self):
        with self.assertRaises(ValueError):
            o.validate_plan(self.good(goal_complete="false"))

    def test_normalize_task(self):
        nt = o.normalize_task(make_task(files="a.py", worker="Cloud "))
        self.assertEqual(nt["files"], ["a.py"])
        self.assertEqual(nt["worker"], "cloud")
        with self.assertRaises(ValueError):
            o.normalize_task(make_task(files=[1]))

    def test_review_split(self):
        m = {"tasks": [make_task(id="M1.T1", status="failed"), make_task(id="M1.T2")]}
        rv = {"action": "split", "reason": "r", "note_to_worker": "",
              "new_tasks": [make_task(id="M1.T1a"), make_task(id="M1.T1b")]}
        out = o.validate_review(rv, m, m["tasks"][0])
        self.assertEqual([t["id"] for t in out["new_tasks"]], ["M1.T1a", "M1.T1b"])

    def test_review_split_rejects_duplicates(self):
        m = {"tasks": [make_task(id="M1.T1", status="failed"), make_task(id="M1.T2")]}
        rv = {"action": "split", "reason": "r", "note_to_worker": "",
              "new_tasks": [make_task(id="M1.T2")]}
        with self.assertRaises(ValueError):
            o.validate_review(rv, m, m["tasks"][0])

    def test_review_split_needs_tasks(self):
        m = {"tasks": [make_task()]}
        with self.assertRaises(ValueError):
            o.validate_review({"action": "split", "reason": "r", "note_to_worker": "", "new_tasks": []},
                              m, m["tasks"][0])

    def test_review_retry_clears_tasks(self):
        m = {"tasks": [make_task()]}
        out = o.validate_review({"action": "retry", "reason": "r", "note_to_worker": "fix",
                                 "new_tasks": [make_task()]}, m, m["tasks"][0])
        self.assertEqual(out["new_tasks"], [])


class PlannerFlowTest(unittest.TestCase):
    def test_plan_milestone_retries_on_invalid_plan(self):
        with tempfile.TemporaryDirectory(prefix="orch_b1_") as td:
            proj = Path(td)
            (proj / ".orch").mkdir()
            st = o.State(proj)
            st.data = {"goal": "g", "offset": 0, "milestones": []}
            fp = FakePlanner([{"goal_complete": False, "title": "M", "rationale": "R", "tasks": []},
                              {"goal_complete": False, "title": "M", "rationale": "R",
                               "tasks": [make_task(), make_task(id="M1.T2")]}])
            with mock.patch.object(o, "project_context", return_value="ctx"), \
                    mock.patch.object(o, "CLOUD", False), mock.patch.object(o, "CLOUD_ONLY", False):
                ms = o.plan_milestone(st, fp)
            self.assertEqual(len(fp.calls), 2)
            self.assertIn("kunne ikke bruges", fp.calls[1])
            self.assertEqual(ms["status"], "proposed")
            self.assertEqual(ms["tasks"][0]["status"], "pending")
            self.assertEqual(ms["tasks"][0]["attempts"], 0)

    def test_plan_milestone_gives_up(self):
        with tempfile.TemporaryDirectory(prefix="orch_b1_") as td:
            proj = Path(td)
            (proj / ".orch").mkdir()
            st = o.State(proj)
            st.data = {"goal": "g", "offset": 0, "milestones": []}
            fp = FakePlanner([{"goal_complete": False, "title": "M", "rationale": "R", "tasks": []}] * 3)
            with mock.patch.object(o, "project_context", return_value="ctx"), \
                    mock.patch.object(o, "CLOUD", False), mock.patch.object(o, "CLOUD_ONLY", False):
                with self.assertRaises(RuntimeError):
                    o.plan_milestone(st, fp)
            self.assertEqual(len(fp.calls), 3)

    def test_review_failure_retries(self):
        with tempfile.TemporaryDirectory(prefix="orch_b1r_") as td:
            proj = Path(td)
            (proj / ".orch").mkdir()
            st = o.State(proj)
            st.data = {"goal": "g", "offset": 0, "milestones": []}
            task = make_task(id="M1.T1", status="failed", attempts=2)
            m = {"tasks": [task]}
            bad = {"action": "split", "reason": "r", "note_to_worker": "",
                   "new_tasks": [{"id": "M1.T1a"}]}
            good = {"action": "split", "reason": "r", "note_to_worker": "",
                    "new_tasks": [make_task(id="M1.T1a")]}
            fp = FakePlanner([bad, good])
            with mock.patch.object(o, "project_context", return_value="ctx"):
                rv = o.review_failure(st, fp, m, task, "res", "out")
            self.assertEqual(len(fp.calls), 2)
            self.assertEqual(rv["new_tasks"][0]["id"], "M1.T1a")


class StateAndLockTest(unittest.TestCase):
    def test_state_save_is_atomic_and_keeps_backup(self):
        with tempfile.TemporaryDirectory(prefix="orch_state_") as td:
            proj = Path(td) / "p"
            (proj / ".orch").mkdir(parents=True)
            st = o.State(proj)
            st.data = {"goal": "g", "milestones": [], "offset": 0}
            st.save()
            self.assertTrue((proj / ".orch" / "plan.json").exists())
            self.assertFalse((proj / ".orch" / "plan.tmp").exists())
            self.assertFalse((proj / ".orch" / "logs" / "plan.bak.json").exists())
            st.data["goal"] = "g2"
            st.save()
            bak = json.loads((proj / ".orch" / "logs" / "plan.bak.json").read_text(encoding="utf-8"))
            cur = json.loads((proj / ".orch" / "plan.json").read_text(encoding="utf-8"))
            self.assertEqual((bak["goal"], cur["goal"]), ("g", "g2"))

    def test_run_lock(self):
        with tempfile.TemporaryDirectory(prefix="orch_lock_") as td:
            d = Path(td) / ".orch"
            d.mkdir()
            st = type("S", (), {"dir": d})()
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
            try:
                (d / "RUN.lock").write_text(str(child.pid), encoding="utf-8")
                self.assertFalse(o.acquire_run_lock(st))
                child.terminate()
                child.wait(timeout=10)
                self.assertTrue(o.acquire_run_lock(st))
                self.assertEqual((d / "RUN.lock").read_text(encoding="utf-8"), str(os.getpid()))
                (d / "RUN.lock").write_text("999999", encoding="utf-8")
                o.release_run_lock(st)
                self.assertTrue((d / "RUN.lock").exists())   # not ours: left alone
                (d / "RUN.lock").write_text(str(os.getpid()), encoding="utf-8")
                o.release_run_lock(st)
                self.assertFalse((d / "RUN.lock").exists())
            finally:
                if child.poll() is None:
                    child.terminate()


class BudgetTest(unittest.TestCase):
    def test_spend_counts_all_registered_projects(self):
        with tempfile.TemporaryDirectory(prefix="orch_budget_") as td:
            tmp = Path(td)
            a, b, c = tmp / "a", tmp / "b", tmp / "elsewhere" / "c"
            for d, usd in ((a, 1.0), (b, 2.0), (c, 4.0)):
                (d / ".orch" / "logs").mkdir(parents=True)
                (d / ".orch" / "plan.json").write_text("{}", encoding="utf-8")
                (d / ".orch" / "logs" / "cloud-usage.jsonl").write_text(
                    json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "task": "M1.T1", "usd": usd}) + "\n",
                    encoding="utf-8")
            pj = tmp / "projects.json"
            pj.write_text(json.dumps({"projects": [{"path": str(a)}, {"path": str(b)}, {"path": str(c)}]}),
                          encoding="utf-8")
            with mock.patch.object(wv, "PROJECTS_FILE", pj):
                total = wv.spend_history(a / ".orch")["total"]["today"]
            self.assertAlmostEqual(total, 7.0)


class NtfyTest(unittest.TestCase):
    def test_target_from_env(self):
        with mock.patch.dict(os.environ, {"ORCH_NTFY": "mytopic"}):
            self.assertEqual(o.ntfy_target(), "https://ntfy.sh/mytopic")
        with mock.patch.dict(os.environ, {"ORCH_NTFY": "https://example.org/ntfy/t/"}):
            self.assertEqual(o.ntfy_target(), "https://example.org/ntfy/t")

    def test_send_adds_topic(self):
        seen = {}

        class Resp:
            def read(self):
                return b""

        def fake(req, timeout=None):
            seen["url"] = req.full_url
            seen["data"] = json.loads(req.data.decode("utf-8"))
            return Resp()

        with mock.patch.dict(os.environ, {"ORCH_NTFY": "mytopic"}), \
                mock.patch("orch_common.urllib.request.urlopen", fake):
            ok, err = o.ntfy_send({"title": "t", "message": "m"})
        self.assertEqual((ok, err), (True, None))
        self.assertEqual(seen["url"], "https://ntfy.sh/")
        self.assertEqual(seen["data"]["topic"], "mytopic")


class RedTestCheckTest(unittest.TestCase):
    def _setup(self):
        tmp = Path(tempfile.mkdtemp(prefix="orch_red_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        proj = tmp / "p"
        base = make_repo(proj, {"README.md": "x\n", "tests/test_a.py": "old test\n"})
        (proj / "tests" / "test_a.py").write_text("new test\n", encoding="utf-8")
        git(proj, "add", "-A")
        logs = proj / ".orch" / "logs"
        logs.mkdir(parents=True)
        st = type("S", (), {"proj": proj, "logs": logs})()
        return proj, base, st

    def test_red_check_copies_new_tests_to_base_and_flags_pass(self):
        proj, base, st = self._setup()
        calls = []

        def fake_exec(st_, task, tag, cwd=None):
            cwd = Path(cwd)
            calls.append((tag, cwd))
            self.assertEqual((cwd / "tests" / "test_a.py").read_text(encoding="utf-8"), "new test\n")
            self.assertTrue((cwd / "README.md").exists())
            return True, "passed on base"

        task = {"id": "M1.T1", "files": ["src/a.py"], "test": r"python tests\test_a.py"}
        with mock.patch.object(o, "RED_TEST", True), mock.patch.object(o, "exec_test", fake_exec):
            out = o.red_test_check(st, task, base)
        self.assertEqual(out, "passed on base")
        self.assertEqual(len(calls), 1)
        self.assertFalse(calls[0][1].exists())   # the worktree is cleaned up

    def test_red_check_failing_on_base_is_fine(self):
        proj, base, st = self._setup()
        task = {"id": "M1.T1", "files": ["src/a.py"], "test": r"python tests\test_a.py"}
        with mock.patch.object(o, "RED_TEST", True), \
                mock.patch.object(o, "exec_test", lambda *a, **k: (False, "failed on base")):
            self.assertIsNone(o.red_test_check(st, task, base))

    def test_red_check_off_by_default(self):
        proj, base, st = self._setup()
        task = {"id": "M1.T1", "files": ["src/a.py"], "test": r"python tests\test_a.py"}
        with mock.patch.object(o, "RED_TEST", False):
            self.assertIsNone(o.red_test_check(st, task, base))


class WorkerResultTest(unittest.TestCase):
    def test_fenced_json(self):
        text = ('RESULTAT:\n```json\n{"summary": "lavede X", "files": ["a.py"], "test": "ok", '
                '"problems": ""}\n```\n')
        d = o.parse_worker_result(text)
        self.assertEqual(d["summary"], "lavede X")
        info = o.worker_result_info(d)
        self.assertEqual(info["files"], ["a.py"])
        self.assertNotIn("problems", info)   # an empty problems field is dropped
        t = o.result_text({"result_info": info})
        self.assertIn("Sammenfatning: lavede X", t)
        self.assertIn("Filer: a.py", t)

    def test_inline_json_and_fallback(self):
        self.assertEqual(o.parse_worker_result('alt ok {"summary": "færdig"} slut')["summary"], "færdig")
        self.assertIsNone(o.parse_worker_result("ingen json her"))
        self.assertEqual(o.result_text({"result": "raw text"}), "raw text")
        self.assertEqual(o.worker_result_info({"files": [True, "b.py"]})["files"], ["b.py"])

    def test_unknown_json_is_ignored(self):
        self.assertIsNone(o.parse_worker_result('{"foo": 1}'))


class SnapshotTest(unittest.TestCase):
    def test_snapshot_captures_worktree_without_moving_head(self):
        with tempfile.TemporaryDirectory(prefix="orch_snap_") as td:
            proj = Path(td) / "p"
            base = make_repo(proj, {"README.md": "x\n", "a.txt": "one\n"})
            (proj / "a.txt").write_text("two\n", encoding="utf-8")
            (proj / "new.txt").write_text("new\n", encoding="utf-8")
            st = type("S", (), {"proj": proj})()
            with mock.patch.object(o, "SNAPSHOT", True):
                sha = o.snapshot_working_tree(st, {"id": "M1.T1", "attempts": 1})
            self.assertTrue(sha)
            self.assertEqual(git(proj, "rev-parse", "refs/orch/M1.T1/1").strip(), sha)
            self.assertEqual(git(proj, "rev-parse", "HEAD").strip(), base)
            self.assertEqual(git(proj, "show", f"{sha}:a.txt"), "two\n")
            self.assertEqual(git(proj, "show", f"{sha}:new.txt"), "new\n")
            self.assertEqual(git(proj, "diff", "--cached", "--name-only").strip(), "")
            self.assertIn("new.txt", git(proj, "status", "--porcelain"))

    def test_snapshot_can_be_disabled(self):
        with tempfile.TemporaryDirectory(prefix="orch_snap_") as td:
            proj = Path(td) / "p"
            make_repo(proj, {"README.md": "x\n"})
            st = type("S", (), {"proj": proj})()
            with mock.patch.object(o, "SNAPSHOT", False):
                self.assertIsNone(o.snapshot_working_tree(st, {"id": "M1.T1", "attempts": 1}))


class TestAllowTest(unittest.TestCase):
    def test_program_and_allow(self):
        self.assertEqual(o.test_program('python tools\\x.py'), "python")
        self.assertEqual(o.test_program('"C:\\Python312\\python.exe" x.py'), "C:\\Python312\\python.exe")
        with mock.patch.object(o, "TEST_ALLOW", []):
            self.assertTrue(o.test_allowed("node x.js"))
        with mock.patch.object(o, "TEST_ALLOW", ["python", "node"]):
            self.assertTrue(o.test_allowed("python tools\\x.py"))
            self.assertTrue(o.test_allowed('"C:\\Python312\\python.exe" tools\\x.py'))
            self.assertTrue(o.test_allowed('pwsh -Command "node x.js"'))
            self.assertFalse(o.test_allowed("cmd /c dir"))
            self.assertFalse(o.test_allowed(""))

    def test_exec_test_blocks_program_not_on_list(self):
        with tempfile.TemporaryDirectory(prefix="orch_allow_") as td:
            proj = Path(td)
            logs = proj / ".orch" / "logs"
            logs.mkdir(parents=True)
            st = type("S", (), {"proj": proj, "logs": logs})()
            task = {"id": "M1.T1", "attempts": 1, "test": "cmd /c dir"}
            with mock.patch.object(o, "TEST_ALLOW", ["python"]):
                ok, out = o.exec_test(st, task, "test")
            self.assertFalse(ok)
            self.assertIn("ikke på listen", out)
            self.assertFalse((logs / "M1.T1-1.test.ps1").exists())


class StopReasonTest(unittest.TestCase):
    def test_record_stop_writes_file(self):
        with tempfile.TemporaryDirectory(prefix="orch_stop_") as td:
            proj = Path(td) / "p"
            (proj / ".orch").mkdir(parents=True)
            st = type("S", (), {"proj": proj, "dir": proj / ".orch"})()
            o.record_stop(st, "Du satte pause efter opgaven.", "user")
            d = json.loads((st.dir / "STOPPED.json").read_text(encoding="utf-8"))
            self.assertEqual(d["reason"], "Du satte pause efter opgaven.")
            self.assertEqual(d["kind"], "user")
            self.assertEqual(d["pid"], os.getpid())
            self.assertIn("at", d)


class SaveRetryTest(unittest.TestCase):
    def test_save_retries_when_plan_is_briefly_locked(self):
        with tempfile.TemporaryDirectory(prefix="orch_retry_") as td:
            proj = Path(td) / "p"
            (proj / ".orch").mkdir(parents=True)
            (proj / ".orch" / "plan.json").write_text(
                json.dumps({"goal": "g", "offset": 0, "milestones": []}), encoding="utf-8")
            st = o.State(proj)
            st.data["goal"] = "nyt"
            real_replace = os.replace
            calls = {"n": 0}

            def flaky(a, b):
                calls["n"] += 1
                if calls["n"] <= 2:
                    raise PermissionError(13, "Access is denied")
                return real_replace(a, b)

            with mock.patch.object(o.os, "replace", side_effect=flaky), \
                 mock.patch.object(o.time, "sleep"):
                st.save()
            self.assertEqual(calls["n"], 3)
            saved = json.loads((proj / ".orch" / "plan.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["goal"], "nyt")


class DoctorTest(unittest.TestCase):
    def test_doctor_runs_with_a_project(self):
        with tempfile.TemporaryDirectory(prefix="orch_doc_") as td:
            proj = Path(td) / "p"
            (proj / ".orch").mkdir(parents=True)
            (proj / ".orch" / "plan.json").write_text(json.dumps(
                {"goal": "g", "offset": 0, "milestones": []}), encoding="utf-8")
            self.assertIsNone(o.cmd_doctor(str(proj)))


class GuardTest(unittest.TestCase):
    def _repo(self, files):
        tmp = Path(tempfile.mkdtemp(prefix="orch_guard_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        proj = tmp / "p"
        base = make_repo(proj, files)
        return proj, base

    def _guard(self, proj, base, task, test="python tests/test_a.py"):
        git(proj, "add", "-A")
        st = type("S", (), {"proj": proj})()
        return o.guard_check(st, dict(task, test=test), base)

    def test_changed_test_file_not_declared_is_flagged(self):
        proj, base = self._repo({"README.md": "x\n", "tests/test_a.py": "assert True\n"})
        (proj / "tests" / "test_a.py").write_text("assert True  # ok\n", encoding="utf-8")
        found = self._guard(proj, base, {"files": ["src/app.py"]})
        self.assertTrue(any("test_a.py" in f for f in found), found)

    def test_declared_test_file_is_allowed(self):
        proj, base = self._repo({"README.md": "x\n", "tests/test_a.py": "assert True\n"})
        (proj / "tests" / "test_a.py").write_text("assert True  # ok\n", encoding="utf-8")
        found = self._guard(proj, base, {"files": ["tests/test_a.py"]})
        self.assertEqual(found, [])

    def test_findings_test_report_is_not_a_test_file(self):
        proj, base = self._repo({"README.md": "x\n", "findings/test_report.txt": "a\n",
                                 "tests/test_a.py": "assert True\n"})
        (proj / "findings" / "test_report.txt").write_text("b\n", encoding="utf-8")
        found = self._guard(proj, base, {"files": ["src/app.py"]})
        self.assertEqual(found, [])

    def test_findings_excluded_from_changed_test_files(self):
        proj, base = self._repo({"README.md": "x\n"})
        (proj / "findings").mkdir()
        (proj / "findings" / "test_report.txt").write_text("ok", encoding="utf-8")
        (proj / "tests").mkdir()
        (proj / "tests" / "test_bar.py").write_text("ok", encoding="utf-8")
        git(proj, "add", "-A")
        st = type("S", (), {"proj": proj})()
        got = o.changed_test_files(st, {"test": r"python tests\test_bar.py"}, base)
        self.assertEqual(got, ["tests/test_bar.py"])

    def test_mock_allowed_in_unit_test_folder(self):
        proj, base = self._repo({"README.md": "x\n", "tests/test_a.py": "assert True\n",
                                 "__tests__/a.js": "x\n"})
        (proj / "__tests__" / "a.js").write_text('const fake = "mock data";\n', encoding="utf-8")
        found = self._guard(proj, base, {"files": ["tests/test_a.py"]})
        self.assertFalse(any("a.js" in f for f in found), found)

    def test_temp_diag_flagged_even_in_unit_test_folder(self):
        proj, base = self._repo({"README.md": "x\n", "tests/test_a.py": "assert True\n",
                                 "__tests__/a.js": "x\n"})
        (proj / "__tests__" / "a.js").write_text("x\n// TEMP DIAG\n", encoding="utf-8")
        found = self._guard(proj, base, {"files": ["tests/test_a.py"]})
        self.assertTrue(any("a.js" in f for f in found), found)

    def test_negated_mock_is_ignored(self):
        proj, base = self._repo({"README.md": "x\n", "src/app.py": "x = 1\n",
                                 "tests/test_a.py": "assert True\n"})
        (proj / "src" / "app.py").write_text("x = 1\n# ingen mock her\n", encoding="utf-8")
        found = self._guard(proj, base, {"files": ["src/app.py"]})
        self.assertEqual(found, [])

    def test_long_line_is_ignored(self):
        proj, base = self._repo({"README.md": "x\n", "src/app.py": "x = 1\n",
                                 "tests/test_a.py": "assert True\n"})
        long_line = "y = 1  # " + "a" * 320 + " mock\n"
        (proj / "src" / "app.py").write_text("x = 1\n" + long_line, encoding="utf-8")
        found = self._guard(proj, base, {"files": ["src/app.py"]})
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
