"""The lines at the left of the page's header: who reviews what. They must say what the run really does."""
import json, os, re, shutil, subprocess, sys, tempfile, types, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import orchestrator as o
import webview


class Reviewers(unittest.TestCase):
    def ask(self, settings, run=None):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
            rows = webview.reviewers(Path(d), run or {})
        self.models = {r["key"]: r["model"] for r in rows}
        self.next = {r["key"]: (r["next"]["who"], r["next"]["model"]) for r in rows if "next" in r}
        return {r["key"]: r["who"] for r in rows}

    def test_a_project_with_nothing_chosen(self):
        self.assertEqual(self.ask({}), {"test": "deepseek", "milestone": "deepseek", "fail": "deepseek",
                                        "worker": "claude", "guard": "deepseek"})

    def test_the_chosen_models(self):
        r = self.ask({"planner": "claude", "claude_model": "opus", "test_reviewer": "nvidia", "test_review_nvidia_model": "a/b",
                      "worker_score": "deepseek"})
        self.assertEqual((r["test"], r["worker"], r["guard"]), ("nvidia", "deepseek", "claude"))
        self.assertEqual((self.models["test"], self.models["guard"]), ("a/b", "claude-opus"))

    def test_claude_as_test_reviewer(self):
        self.assertEqual((self.ask({"test_reviewer": "claude"})["test"], self.models["test"]), ("claude", "claude-sonnet"))
        self.ask({"test_reviewer": "claude", "test_review_claude_model": "haiku"})
        self.assertEqual(self.models["test"], "claude-haiku")
        self.assertEqual(self.ask({"test_reviewer": "claude", "cloud": "off"})["test"], "off")

    def test_a_local_project_shows_no_cloud_reviewer(self):
        r = self.ask({"planner": "local", "cloud": "off", "guard_auto": "0"})
        self.assertEqual(r, {"test": "off", "milestone": "off", "fail": "off", "worker": "calc", "guard": "you"})
        self.assertEqual(self.ask({"cloud": "off", "test_reviewer": "local"})["test"], "local")
        self.assertEqual(self.ask({"cloud": "off", "test_reviewer": "gemini"})["test"], "off")

    def test_claude_judges_for_a_local_planner(self):
        self.assertEqual(self.ask({"planner": "local"})["guard"], "claude")

    def test_what_is_turned_off(self):
        r = self.ask({"review_tests": "0", "review_milestone": "0", "worker_score": "0"})
        self.assertEqual((r["test"], r["milestone"], r["fail"], r["worker"]), ("off",) * 4)
        r = self.ask({"review_tests": "0"})
        self.assertEqual((r["test"], r["milestone"], r["fail"]), ("off", "deepseek", "deepseek"))

    def test_a_run_shows_what_it_runs_with_not_what_is_saved_for_later(self):
        run = {"picked": {"test_reviewer": "nvidia"}, "planner": "claude", "worker": "dsh", "no_cloud": False}
        r = self.ask({"test_reviewer": "gemini", "planner": "deepseek", "cloud": "off"}, run)
        self.assertEqual((r["test"], r["milestone"], r["guard"]), ("nvidia", "deepseek", "claude"))

    def test_a_model_of_its_own_for_each_job(self):
        r = self.ask({"milestone_reviewer": "claude:opus", "fail_reviewer": "gemini:g-1", "worker_score": "nvidia:a/b",
                      "guard_judge": "deepseek:deepseek-v4-pro", "test_review_deepseek_model": "deepseek-v4-pro"})
        self.assertEqual(r, {"test": "deepseek", "milestone": "claude", "fail": "gemini", "worker": "nvidia", "guard": "deepseek"})
        self.assertEqual(self.models, {"test": "deepseek-v4-pro", "milestone": "claude-opus", "fail": "g-1", "worker": "a/b",
                                       "guard": "deepseek-v4-pro"})
        self.assertEqual(self.ask({"fail_reviewer": "off"})["fail"], "off")

    def test_with_the_cloud_off_a_chosen_cloud_model_is_not_shown(self):
        chosen = {"cloud": "off", "planner": "local", "worker_score": "claude:opus", "guard_judge": "gemini:g"}
        r = self.ask({**chosen, "milestone_reviewer": "claude:opus", "fail_reviewer": "gemini:g"})
        self.assertEqual((r["milestone"], r["fail"], r["worker"], r["guard"]), ("off", "off", "calc", "claude"))
        r = self.ask({"cloud": "off", "planner": "local", "milestone_reviewer": "local:q", "worker_score": "local:q", "guard_judge": "local:q"})
        self.assertEqual((r["milestone"], r["worker"], r["guard"]), ("local",) * 3)

    def test_a_choice_the_run_has_not_taken_yet(self):
        run = {"picked": {}, "planner": "claude", "worker": "dsh", "no_cloud": False}
        self.ask({"milestone_reviewer": "claude:haiku"}, run)
        self.assertEqual((self.models["milestone"], self.next), ("deepseek-flash", {"milestone": ("claude", "claude-haiku")}))
        self.ask({}, run)
        self.assertEqual(self.next, {})


class Run(unittest.TestCase):
    """What the run does with the choices."""

    def start(self, cloud=True, key="k", **env):
        cfg = {"key": key, "base_url": "u", "max_tokens": 1}
        env = {**{e: "" for e, _ in o.ROLE_ENV.values()}, "DEEPSEEK_API_KEY": key, **env}
        with mock.patch.dict(os.environ, env), mock.patch.object(o, "say"), mock.patch.object(o, "load_user_env"), \
                mock.patch.object(o, "cloud_config", return_value=cfg), mock.patch.object(o, "ROLE_REVIEWERS", {}):
            o.start_role_reviewers(cloud)
            return dict(o.ROLE_REVIEWERS)

    def test_each_job_gets_its_model(self):
        r = self.start(ORCH_MILESTONE_REVIEWER="claude:opus", ORCH_FAIL_REVIEWER="gemini:g", ORCH_WORKER_SCORE="nvidia:a/b",
                       ORCH_GUARD_JUDGE="local:qwen:x")
        self.assertEqual({k: (type(v), v.model) for k, v in r.items()},
                         {"milestone": (o.ClaudeReviewer, "opus"), "fail": (o.GeminiReviewer, "g"), "worker": (o.NvidiaReviewer, "a/b"),
                          "guard": (o.LocalReviewer, "qwen:x")})

    def test_nothing_chosen_is_as_before(self):
        self.assertEqual(self.start(ORCH_WORKER_SCORE="deepseek"), {})
        with mock.patch.object(o, "ROLE_REVIEWERS", {}), mock.patch.object(o, "REVIEWER", "ds"):
            self.assertEqual((o.role_reviewer("milestone"), o.role_reviewer("fail")), ("ds", "ds"))
        with mock.patch.object(o, "ROLE_REVIEWERS", {"fail": None}), mock.patch.object(o, "REVIEWER", "ds"):
            self.assertIsNone(o.role_reviewer("fail"))
        self.assertEqual(self.start(ORCH_FAIL_REVIEWER="off"), {"fail": None})

    def test_without_the_cloud_or_a_key(self):
        cloud = {"ORCH_MILESTONE_REVIEWER": "claude:opus", "ORCH_FAIL_REVIEWER": "deepseek:d", "ORCH_GUARD_JUDGE": "gemini:g"}
        self.assertEqual(self.start(False, **cloud), {})
        self.assertEqual(list(self.start(False, ORCH_MILESTONE_REVIEWER="local:q", ORCH_GUARD_JUDGE="claude:opus")), ["milestone", "guard"])
        self.assertEqual(list(self.start(key="", **cloud)), ["milestone"])

    def test_the_chosen_model_reviews_the_milestone(self):
        mine, ds = mock.Mock(), mock.Mock()
        mine.review.return_value = None
        st = types.SimpleNamespace(data={"goal": "g"}, proj=Path("."), logs=Path("."), dir=Path("."))
        m = {"title": "M1", "rationale": "", "tasks": []}
        with mock.patch.multiple(o, ROLE_REVIEWERS={"milestone": mine}, REVIEWER=ds, REVIEW_MILESTONE=True, milestone_base=lambda *a: "b",
                                 milestone_commits=lambda *a: ([("c", "s", ["x.py"])], []), git=lambda *a, **k: "x.py", whole_files=lambda *a: "",
                                 user_note=lambda st: "", say=mock.Mock()):
            o.review_milestone(st, m)
        self.assertEqual((mine.review.call_count, ds.review.call_count), (1, 0))

    def test_the_guard_asks_the_chosen_model_first(self):
        claude = o.ClaudeReviewer("opus")
        with mock.patch.multiple(o, ROLE_REVIEWERS={"guard": claude}, ACTIVE_PLANNER=None, say=mock.Mock(), REVIEWER=mock.Mock()):
            judges = o.guard_judges()
            self.assertEqual(([j[0] for j in judges], judges[0][2]), (["Claude"] * 3, True))
            with mock.patch.object(o, "claude_cli_call", side_effect=RuntimeError("limit")):
                self.assertIsNone(judges[0][1]("s", "u"))     # DeepSeek must not judge in Claude's name
            o.REVIEWER.review.assert_not_called()
        with mock.patch.multiple(o, ROLE_REVIEWERS={"guard": o.LocalReviewer("q")}, ACTIVE_PLANNER=None):
            self.assertEqual([(j[0], j[2]) for j in o.guard_judges()], [("Den lokale model", False)])

    def test_the_score(self):
        st, planner = types.SimpleNamespace(logs=Path(".")), types.SimpleNamespace(name="local")
        names = lambda **kw: [n for n, _ in self.judges(st, **{"ACTIVE_PLANNER": None, "WORKER": "dsh", "CLOUD": True, "REVIEWER": "ds", **kw})]
        self.assertEqual(names(ROLE_REVIEWERS={"worker": o.ClaudeReviewer("opus")}, WORKER_SCORE="claude:opus"), ["Claude", "DeepSeek"])
        self.assertEqual(names(ROLE_REVIEWERS={"worker": o.LocalReviewer("q")}, WORKER_SCORE="local:q"), ["Lokal model"])
        self.assertEqual(names(ROLE_REVIEWERS={"worker": o.ClaudeReviewer("opus")}, WORKER_SCORE="claude:opus", ACTIVE_PLANNER=planner,
                               CLOUD=False, REVIEWER=None), [])

    def judges(self, st, **kw):
        with mock.patch.multiple(o, **kw):
            return o.score_judges(st, "karakter")


class Save(unittest.TestCase):
    def test_what_can_be_saved(self):
        good = {"milestone_reviewer": "local:qwen4-35b-64k:latest", "fail_reviewer": "off", "guard_judge": "nvidia:a/b",
                "worker_score": "claude:opus", "test_review_deepseek_model": "deepseek-v4-pro"}
        self.assertEqual(webview.clean_settings(good), (good, None))
        self.assertTrue(all(k in o.SETTINGS_ENV for k in good))
        for old in ("claude", "deepseek", "0"):
            self.assertEqual(webview.clean_settings({"worker_score": old}), ({"worker_score": old}, None))
        for k, v in (("milestone_reviewer", "gpt:x"), ("milestone_reviewer", "off"), ("guard_judge", "claude:x"), ("fail_reviewer", "local:q"),
                     ("worker_score", "nvidia:a b"), ("worker_score", "nvidia:")):
            self.assertIsNotNone(webview.clean_settings({k: v})[1], (k, v))


@unittest.skipUnless(shutil.which("node"), "node mangler")
class Picker(unittest.TestCase):
    """The choices in the picker, run in node with the functions from the page."""
    OPT = {"cloud_models": {"deepseek": ["deepseek-flash", "deepseek-v4-pro"], "nvidia": ["n/one", "n/two"], "gemini": ["gemini-3.8-flash"]},
           "ollama": ["qwen4-35b-64k:latest", "nomic-embed:latest"]}

    def items(self, *asked):
        src = Path(webview.__file__).read_text(encoding="utf-8")
        part = src[src.index("const REV_KEY ="):src.index("function revChoice(")]
        js = f"const niceModel = x => x;\n{part}\nconsole.log(JSON.stringify({json.dumps(asked)}.map(([r, s]) => revItems(r, s, {json.dumps(self.OPT)}, null))));"
        r = subprocess.run(["node", "-"], input=js, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return [[x for x in l if "ch" in x] for l in json.loads(r.stdout)]

    def test_every_choice_can_be_saved_and_is_then_the_marked_one(self):
        roles = ("test", "milestone", "fail", "worker", "guard")
        rows = [(role, x["ch"]) for role, l in zip(roles, self.items(*[(r, {}) for r in roles])) for x in l]
        self.assertGreater(len(rows), 40)
        for (role, ch), after in zip(rows, self.items(*[(role, {k: v for k, v in ch.items() if v}) for role, ch in rows])):
            self.assertIsNone(webview.clean_settings(ch)[1], ch)
            self.assertEqual([x["ch"] for x in after if x["cur"]], [ch], role)

    def test_the_standard_is_marked_when_nothing_is_chosen(self):
        l = self.items(*[(r, {}) for r in ("test", "milestone", "fail", "worker", "guard")])
        self.assertEqual([[re.sub(r"^\S+ ", "", x["label"]) for x in i if x["cur"]] for i in l],
                         [["DeepSeek"], ["DeepSeek"], ["DeepSeek"], ["Claude · Sonnet"], ["Samme som planlæggeren"]])

    def flip(self, role, st):
        src = Path(webview.__file__).read_text(encoding="utf-8")
        part = src[src.index("const REV_KEY ="):src.index("function revChoice(")]
        r = subprocess.run(["node", "-"], input=f"{part}\nconsole.log(JSON.stringify(revFlip({json.dumps(role)}, {json.dumps(st)})));",
                           capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        new, err = webview.clean_settings({**st, **json.loads(r.stdout)})
        self.assertIsNone(err)
        return new

    def test_a_right_click_turns_it_off_and_the_next_one_brings_the_model_back(self):
        chosen = {"test": {"test_reviewer": "nvidia", "test_review_nvidia_model": "a/b"}, "milestone": {"milestone_reviewer": "nvidia:a/b"},
                  "fail": {"fail_reviewer": "opencode:g"}, "worker": {"worker_score": "claude"}, "guard": {"guard_judge": "gemini:g"}}
        for role, st in chosen.items():
            for start in (st, {}):
                off = self.flip(role, start)
                on = self.flip(role, off)
                rows = lambda s: {r["key"]: (r["who"], r["model"]) for r in webview._reviewers(s, {})}
                self.assertEqual(rows(off)[role][0], "you" if role == "guard" else "off", role)
                self.assertEqual({k: v for k, v in rows(off).items() if k != role}, {k: v for k, v in rows(start).items() if k != role})
                self.assertEqual(rows(on), rows(start), role)

    def test_no_local_model_while_the_worker_works_and_no_cloud_when_it_is_off(self):
        fail, test, guard = self.items(("fail", {}), ("test", {"cloud": "off"}), ("guard", {"cloud": "off"}))
        self.assertFalse([x for x in fail if "🖥" in x["label"]])
        self.assertEqual([x["label"][0] for x in test if not x.get("off")], ["🖥", "🚫"])
        self.assertTrue(all(not x.get("off") for x in guard if "Claude" in x["label"]))


if __name__ == "__main__":
    unittest.main()
