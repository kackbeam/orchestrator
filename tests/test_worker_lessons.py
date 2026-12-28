"""Rules learned from a worker model's recurring weaknesses."""
import json, os, sys, tempfile, threading, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import orchestrator
import webview
import worker_lessons as wl


def plan(*scores, model="deepseek-flash", by="Claude"):
    """A project whose milestones got these (time, score, weaknesses)."""
    return {"milestones": [{"title": f"M{t}", "worker_score": {"by": by, "at": t, "workers": [
        {"model": model, "score": s, "bad": bad}]}} for t, s, bad in scores]}


def answer(text="Kør koden i testen", milestones=(1, 2), why="Svage tests"):
    return lambda *a: {"rules": [{"text": text, "why": why, "milestones": list(milestones)}]}


class LessonsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = mock.patch.object(wl, "FILE", Path(tmp.name) / "worker-lessons.json")
        p.start()
        self.addCleanup(p.stop)
        self.plans = [plan((1, 6, ["svage tests"]), (3, 8, [])), plan((2, 5, ["tests uden værdi"]))]
        self.said = []

    def suggest(self, ask, model="deepseek-flash", plans=None):
        return wl.suggest(model, plans or self.plans, [("J", ask)], "FIXED", self.said.append)

    def test_a_suggestion_waits_and_then_follows_the_model(self):
        r, = self.suggest(answer())
        self.assertEqual((r["seen"], r["projects"], r["status"]), (2, 2, "waiting"))
        self.assertEqual((wl.waiting(), wl.block("deepseek-flash")), (1, ""))      # not used before it is approved
        wl.act(r["id"], "use")
        self.assertIn("- Kør koden i testen", wl.block("deepseek-flash"))
        self.assertEqual((wl.waiting(), wl.block("claude-opus")), (0, ""))         # no other model gets it
        wl.act(r["id"], "edit", " Kør  koden,\nog tjek svaret ")
        self.assertIn("- Kør koden, og tjek svaret\n", wl.block("deepseek-flash"))
        wl.act(r["id"], "reject")
        self.assertEqual(wl.block("deepseek-flash"), "")
        self.assertEqual(self.suggest(answer("Kør koden, og tjek svaret!")), [])

    def test_a_known_rule_is_not_suggested_again(self):
        r, = self.suggest(answer())
        wl.act(r["id"], "reject")
        self.assertEqual(self.suggest(answer("kør koden i testen.")), [])
        self.assertEqual(len(wl.load()), 1)

    def test_context_size_does_not_matter(self):
        for name in ("qwen4-35b-64k:latest", "qwen4-35b-128k", "qwen4-35b"):
            self.assertEqual(wl.family(name), "qwen4-35b")
        for name in ("qwen/qwen4-35b-a3b", "strata-qwen4-35b-128k"):       # the same model somewhere else
            self.assertEqual(wl.family(name), "qwen4-35b")
        self.assertEqual(wl.family("nvidia/nemotron-3.5-super-vl-120b-a12b"), "nvidia/nemotron-3.5-super-vl-120b-a12b")

    def test_deepseek_flash_shares_its_rules_with_opencode_go(self):
        self.assertEqual(wl.family("deepseek-v4.1-flash"), "deepseek-flash")
        self.assertEqual(wl.family("deepseek-v4-pro"), "deepseek-v4-pro")
        wl.FILE.write_text(json.dumps({"rules": [       # saved before the two names shared their rules
            {"id": "a", "model": "deepseek-flash", "status": "active", "text": "Regel A", "since": 1},
            {"id": "b", "model": "deepseek-v4.1-flash", "status": "active", "text": "Regel B", "since": 2},
            {"id": "c", "model": "claude-opus", "status": "active", "text": "Regel C", "since": 3}]}), encoding="utf-8")
        for name in ("deepseek-flash", "deepseek-v4.1-flash"):
            self.assertIn("- Regel A\n- Regel B\n", wl.block(name))
            self.assertNotIn("Regel C", wl.block(name))
        self.assertEqual([(g["model"], len(g["rules"])) for g in wl.info([])], [("claude-opus", 1), ("deepseek-flash", 2)])
        wl.act("b", "reject")       # the next change saves the move
        a, b, c = json.loads(wl.FILE.read_text(encoding="utf-8"))["rules"]
        self.assertEqual((a["own"][0], b["model"], b["own"][0]), ("deepseek-flash", "deepseek-flash", "deepseek-v4.1-flash"))
        self.assertNotIn("own", c)
        self.assertEqual(wl.load()[0]["own"], a["own"])     # the time stays

    def test_a_rule_for_reverse_engineering_only(self):
        r, = self.suggest(answer("Angiv beviset for hvert navn"))
        wl.act(r["id"], "use")
        wl.act(r["id"], "scope")
        self.assertEqual(wl.info([])[0]["rules"][0]["only"], "reverse")
        self.assertEqual((wl.block("deepseek-flash"), wl.block("deepseek-flash", "Byg en webshop")), ("", ""))
        for task in ("Find ud af, hvordan firmwaren starter", "Dekompilér programmet", "python tests\\check_report.py findings\\a.json"):
            self.assertIn("Angiv beviset", wl.block("deepseek-flash", task))
        wl.act(r["id"], "scope")
        self.assertIn("Angiv beviset", wl.block("deepseek-flash", "Byg en webshop"))

    def test_a_rule_with_one_projects_details_is_not_suggested(self):
        for text in ("Ret altid README.md", "Kald gem_log før du stopper", "Gør som i M14"):
            self.assertEqual(self.suggest(answer(text)), [])

    def test_needs_the_weakness_in_several_milestones(self):
        never = mock.Mock(side_effect=AssertionError("must not be asked"))
        self.assertEqual(self.suggest(never, plans=[plan((1, 6, ["x"]), (2, 9, []))]), [])
        self.assertEqual(self.suggest(never, plans=[plan((1, 6, ["x"]), (2, 5, ["y"]), by="")]), [])    # calculated scores
        self.assertEqual(self.suggest(never, model="claude-opus"), [])
        never.assert_not_called()
        for bad in (answer(milestones=(1,)), answer(milestones=(1, 1)), answer(milestones=(1, 9)), answer(text=""),
                    answer(text="a" * 241), lambda *a: {"rules": []}, lambda *a: {"rules": ["x"]}, lambda *a: None):
            self.assertEqual(self.suggest(bad), [])
        self.assertEqual(wl.load(), [])

    def test_the_first_suggestion_that_holds_is_used(self):
        def many(*a):       # seen with a real judge: eight rules, the first built on one milestone only
            return {"rules": [x for t, m in (("Tynd", (1,)), ("God", (1, 2)), ("Også god", (1, 2))) for x in answer(t, m)()["rules"]]}
        self.assertEqual([r["text"] for r in self.suggest(many)], ["God"])
        self.assertEqual(wl.waiting(), 1)

    def test_the_judge_sees_what_it_needs(self):
        ask = mock.Mock(side_effect=answer())
        r, = self.suggest(ask)
        wl.act(r["id"], "use")
        self.suggest(ask)
        text = ask.call_args[0][1]
        self.assertIn("1. (project 1, score 6/10) svage tests\n2. (project 2, score 5/10) tests uden værdi\n", text)
        self.assertIn("# RULES IT ALREADY HAS\n- Kør koden i testen", text)
        self.assertIn("FIXED", text)

    def test_the_next_judge_takes_over(self):
        def down(*a):
            raise RuntimeError("nede")
        self.assertEqual(len(wl.suggest("deepseek-flash", self.plans, [("A", down), ("B", answer())], "", self.said.append)), 1)
        self.assertIn("nede", self.said[0])

    def test_limits(self):
        for i in range(wl.MAX_ACTIVE + 1):
            r, = self.suggest(answer(f"Regel {i}"))
            if i < wl.MAX_ACTIVE:
                wl.act(r["id"], "use")
                if i == wl.MAX_ACTIVE - 1:
                    break
        self.assertEqual(self.suggest(answer("Endnu en")), [])
        with wl.changing() as rules:
            rules.append({"id": "x", "model": "deepseek-flash", "status": "rejected", "text": "gammel"})
        self.assertRaises(wl.Problem, wl.act, "x", "use")
        for args in (("x", "edit"), ("x", "nonsense"), ("nope", "use"), ("x", "edit", " "), ("x", "edit", "a" * 241)):
            self.assertRaises(wl.Problem, wl.act, *args)

    def test_a_damaged_file_is_not_overwritten(self):
        wl.FILE.write_text("{broken", encoding="utf-8")
        self.assertEqual((wl.block("m"), wl.waiting(), webview.lessons_info()), ("", 0, []))
        self.assertRaises(ValueError, wl.act, "x", "use")
        self.assertEqual(wl.FILE.read_text(encoding="utf-8"), "{broken")
        self.assertFalse(wl.FILE.with_suffix(".lock").exists())

    def test_changes_at_the_same_time_are_all_kept(self):
        def add(i):
            with wl.changing() as rules:
                rules.append({"id": str(i), "model": "m", "status": "waiting", "text": f"r{i}"})
        threads = [threading.Thread(target=add, args=(i,)) for i in range(12)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(len(wl.load()), 12)

    def test_the_run_can_turn_it_off(self):
        r, = self.suggest(answer())
        wl.act(r["id"], "use")
        with mock.patch.dict(orchestrator.os.environ, {"ORCH_WORKER_LESSONS": ""}):
            self.assertIn("Kør koden", orchestrator.worker_lessons_block("deepseek-flash", {}))
        with mock.patch.dict(orchestrator.os.environ, {"ORCH_WORKER_LESSONS": "0"}), \
                mock.patch.object(wl, "suggest") as suggest:
            self.assertEqual(orchestrator.worker_lessons_block("deepseek-flash", {}), "")
            orchestrator.suggest_lessons(SimpleNamespace(), {"workers": [{"model": "deepseek-flash", "bad": ["x"]}]})
            suggest.assert_not_called()

    def test_the_prompt_gets_the_rules_of_the_model_that_was_chosen(self):
        for model, text in (("cloud-a", "Regel A"), ("cloud-b", "Regel B"), ("local-c", "Regel C")):
            with wl.changing() as rules:
                rules.append({"id": model, "model": model, "status": "active", "text": text})
        proj = wl.FILE.parent / "proj"
        (proj / ".orch/logs").mkdir(parents=True)
        st = SimpleNamespace(proj=proj, dir=proj / ".orch", logs=proj / ".orch/logs", data={"goal": "g"}, save=lambda: None)
        task = {"id": "M1.T1", "title": "t", "prompt": "p", "files": [], "done_when": "d", "test": "exit 0", "attempts": 1}
        o, seen = orchestrator, []

        def pool_picks_b(st):
            o.CLOUD_MODEL = "cloud-b"
        with mock.patch.multiple(o, WORKER="dsh", CLOUD_MODEL="cloud-a", LIVE=None, LIVE_CLOUD=None, say=mock.DEFAULT, spend=mock.DEFAULT,
                                 load_user_env=mock.DEFAULT, on_claude=lambda t: False, cloud_pool=lambda: [], choose_cloud=pool_picks_b,
                                 worker_model_name=lambda: "local-c-64k", _drive_worker=lambda cmd, prompt, *a: seen.append(prompt)), \
                mock.patch.dict(o.os.environ, {"ORCH_WORKER_LESSONS": ""}):
            for cloud, pool in ((False, []), (True, []), (True, ["x"])):
                with mock.patch.multiple(o, is_cloud=lambda t: cloud, cloud_pool=lambda: pool,
                                         mark_cloud_down=mock.DEFAULT, record_cloud_speed=mock.DEFAULT):
                    o.run_worker(st, task)
                self.assertEqual((st.logs / "M1.T1-1.prompt.txt").read_text(encoding="utf-8"), seen[-1])
        self.assertEqual([[r for r in "ABC" if f"- Regel {r}" in p] for p in seen], [["C"], ["A"], ["B"]])

    def test_a_failing_suggestion_never_stops_the_run(self):
        with mock.patch.object(orchestrator, "_webview", side_effect=RuntimeError("x")), mock.patch.object(orchestrator, "say") as say:
            orchestrator.suggest_lessons(SimpleNamespace(dir="d"), {"workers": [{"model": "m", "bad": ["x"]}]})
        say.assert_called_once()


class ReviewLessonsTest(unittest.TestCase):
    """Rules from what the test reviews sent the model's tasks back for."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        p = mock.patch.object(wl, "FILE", self.dir / "worker-lessons.json")
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(wl._MODELS.clear)

    def project(self, name, *milestones):
        """Milestones of tasks (model, start, sent back?). Returns (plan, log folder)."""
        logs, out = self.dir / name, []
        logs.mkdir()
        for i, tasks in enumerate(milestones, 1):
            m = {"title": f"M{i}", "tasks": []}
            for k, (model, start, back) in enumerate(tasks, 1):
                t = {"id": f"M{i}.T{k}", "title": f"opgave {start}", "attempts": 1, "started_at": start, "finished_at": start + 1, "_test_review": {"sig": "x"}}
                if back:
                    t["review_notes"] = [{"severity": "important", "about": "product", "problem": f"testen kan ikke fejle {start}", "fix": "f", "file": "a"}]
                (logs / f"{t['id']}-1.context.json").write_text(json.dumps({"model": model}), encoding="utf-8")
                m["tasks"].append(t)
            out.append(m)
        return {"milestones": out}, logs

    def ask(self, text="Ødelæg funktionen kort, og se testen fejle", tasks=(1, 2, 3), sharpens="Se testen fejle på det vigtigste krav."):
        self.judge = mock.Mock(return_value={"rules": [{"text": text, "why": "Tests der altid består", "tasks": list(tasks), "sharpens": sharpens}]})
        return self.judge

    def suggest(self, ask, *projects, model="m-64k", use=("reviews", "scores")):
        plans, logs = zip(*projects)
        return wl.suggest(model, plans, [("J", ask)], "- Kør testen.\n- Se testen  fejle på det\n  vigtigste krav.", lambda t: None, logs, use)

    def test_a_rule_from_the_reviews_may_sharpen_a_fixed_rule(self):
        a = self.project("a", [("m-128k", 1, True), ("m-128k", 2, False), ("other", 3, True)], [("m-64k", 4, True)])
        b = self.project("b", [("m-64k", 5, True)])
        r, = self.suggest(self.ask(), a, b)
        self.assertEqual((r["from"], r["seen"], r["projects"], r["status"], r["sharpens"]),
                         ("reviews", 3, 2, "waiting", "Se testen fejle på det vigtigste krav."))
        user = self.judge.call_args[0][1]
        self.assertIn("testen kan ikke fejle 4", user)
        self.assertNotIn("testen kan ikke fejle 3", user)      # another model's task
        self.assertIn("(project 1, milestone 2)", user)
        wl.act(r["id"], "reject")
        self.assertEqual(self.suggest(self.ask(), a, b), [])

    def test_needs_enough_tasks_and_milestones(self):
        one = self.project("a", [("m", i, True) for i in range(1, 5)])
        two = self.project("b", [("m", 1, True)], [("m", 2, True)])
        for p in (one, two):
            self.assertEqual(self.suggest(self.ask(), p), [])
            self.judge.assert_not_called()
        three = self.project("c", [("m", 1, True), ("m", 2, True), ("m", 3, True)], [("m", 4, True)])
        for nums in ((1, 2, 3), (1, 4), (1, 4, 9), "123"):     # one milestone only, too few, a number that is not there
            self.assertEqual(self.suggest(self.ask(tasks=nums), three), [], nums)
        r, = self.suggest(self.ask(tasks=(1, 2, 4), sharpens="En regel der ikke findes"), three)
        self.assertEqual(r["sharpens"], "")
        for text in ("Læs listen i alle *_all.py", "Tjek felt_navn først", "Gør som i M44", "Kig i README.md"):   # one project's own details
            self.assertEqual(self.suggest(self.ask(text=text, tasks=(1, 2, 4)), three), [], text)
        self.assertIsNone(wl.SPECIFIC_RE.search("Fjern funktionen, f.eks. ét kald, og se testen fejle."))

    def test_the_most_common_kind_that_holds_is_chosen(self):
        p = self.project("a", [("m", i, True) for i in range(1, 5)], [("m", 5, True), ("m", 6, True)])
        kinds = [{"text": t, "why": "", "sharpens": "", "kind": "", "tasks": n} for t, n in
                 (("Få", [1, 2, 5]), ("Kun en milepæl", [1, 2, 3, 4]), ("Flest", [2, 3, 5, 6]))] + ["x", {"text": "", "tasks": [1, 2, 3, 4, 5, 6]}]
        r, = self.suggest(lambda *a: {"rules": kinds}, p)
        self.assertEqual((r["text"], r["seen"]), ("Flest", 4))

    def test_the_scores_are_used_when_the_reviews_give_no_rule(self):
        plans = [plan((1, 6, ["x"]), (2, 5, ["y"]), model="m")]
        ask = mock.Mock(side_effect=answer("Regel fra karakterer"))
        self.assertEqual(wl.suggest("m", plans, [("J", ask)], logs=[self.dir], use=["reviews"]), [])
        r, = wl.suggest("m", plans, [("J", ask)], logs=[self.dir])
        self.assertEqual((r["text"], r.get("from")), ("Regel fra karakterer", None))

    def rule(self, since, **more):
        with wl.changing() as rules:
            rules.append({"id": more.get("id", "r"), "model": "m", "status": "active", "text": "Se testen fejle", "why": "w", "from": "reviews", "since": since, **more})

    def judge_says(self, shows):
        """A judge that finds the rule's fault in the cases whose text holds one of these numbers."""
        def ask(system, user, schema):
            self.asked.append(user)
            cases = [x.split(". ", 1) for x in user.split("# CASES\n")[1].splitlines()]
            return {"cases": [{"case": int(n), "rules": [1] if text.split()[-1] in shows else []} for n, text in cases]}
        self.asked = []
        return [("J", ask)]

    def effect(self, a):
        return wl.info([a[0]], [a[1]])[0]["rules"][0]["effect"]

    def test_only_the_rules_own_fault_counts(self):
        a = self.project("a", [("m", n, n in (1, 2, 3, 9.5)) for n in (1, 2, 3, 4, 5, 9.5)] + [("other", 6, True)], [("m", n, n in (11, 12, 13)) for n in range(11, 23)])
        self.rule(10)
        self.assertEqual(self.effect(a)["state"], "new")
        wl.measure([a[0]], [a[1]], self.judge_says({"1", "2", "3", "9.5", "12"}), now=100)
        e = self.effect(a)
        self.assertEqual((e["before"], e["after"]), ([3, 5], [1, 12]))      # sent back for something else does not count; 9.5 was under way
        self.assertEqual(e["state"], "good")
        self.assertNotIn("before", "".join(self.asked).replace("before a", ""))     # the judge is not told what came when

    def test_tasks_from_before_the_names_shared_rules_do_not_praise_a_rule(self):
        go, own = "deepseek-v4.1-flash", "deepseek-flash"
        a = self.project("a", [(own, n, n < 4) for n in range(1, 7)] + [(go, n + .5, True) for n in range(1, 7)],
                         [(go, n, False) for n in range(11, 41)] + [(own, n, False) for n in range(51, 54)] + [(go, n, False) for n in range(61, 64)])
        keys = [c["key"] for c in wl.task_history(own, [a[0]], [a[1]]) if c["names"] == {own}][:3]
        self.rule(10, model=own, own=[own, 50], checked=100, hits=keys)
        e = self.effect(a)
        self.assertEqual((e["before"], e["after"]), ([3, 6], [0, 6]))       # the 30 tasks without the rule are not counted
        self.assertEqual(e["state"], "early")
        with wl.changing() as rules:        # approved again after the names were joined: every task counts
            rules[0]["since"] = 50
        self.assertEqual((self.effect(a)["before"][1], self.effect(a)["after"][1]), (40, 6))

    def test_the_colour(self):
        r = {"since": 10, "checked": 99, "from": "reviews"}
        def state(was, before, now, after, **more):
            cases = [{"key": f"b{i}", "start": 1, "end": 2} for i in range(before)] + [{"key": f"a{i}", "start": 11, "end": 12} for i in range(after)]
            return wl.effect({**r, "hits": [f"b{i}" for i in range(was)] + [f"a{i}" for i in range(now)], **more}, cases)["state"]
        for args, want in {(5, 13, 0, 27): "good", (8, 21, 4, 19): "unsure", (4, 14, 6, 14): "bad", (4, 14, 4, 14): "bad",
                           (6, 32, 5, 8): "early",      # under ten tasks after the rule
                           (2, 20, 0, 10): "early",     # chance alone gives this every third time
                           (3, 4, 0, 20): "early", (0, 20, 3, 20): "early"}.items():     # too little to compare with
            with self.subTest(args):
                self.assertEqual(state(*args), want)
        self.assertEqual(state(4, 6, 0, 5, **{"from": None}), "good")      # a rule from the scores is counted in milestones
        self.assertEqual(state(5, 13, 0, 27, checked=5), "new")

    def test_nothing_is_asked_twice_and_the_rest_waits(self):
        a = self.project("a", [("m", n, True) for n in range(1, 21)])
        self.rule(15.5)
        judges = self.judge_says({"18"})
        self.assertEqual(wl.measure([a[0]], [a[1]], judges, now=100, questions=2), 2)
        self.assertEqual(self.effect(a)["after"], [0, 1])       # only what the judge has seen is counted
        self.assertEqual(wl.measure([a[0]], [a[1]], judges, now=100), 1)
        self.assertEqual(self.effect(a)["after"], [1, 5])
        self.assertEqual(wl.measure([a[0]], [a[1]], judges, now=101), 0)
        self.assertEqual([u.split("# CASES\n")[1].count("\n") + 1 for u in self.asked], [8, 8, 4])

    def test_milestones_scored_at_the_same_time_are_all_measured(self):
        p = {"milestones": [{"title": f"M{n}", "worker_score": {"by": "J", "at": 3, "workers": [{"model": "m", "score": 5, "bad": [f"svag {n}"]}]}} for n in range(1, 11)]}
        self.rule(5, **{"from": None})
        wl.measure([p], [self.dir], self.judge_says({"2", "10"}), now=100)
        self.assertEqual(self.effect((p, self.dir))["before"], [2, 10])

    def test_an_incomplete_answer_is_not_used(self):
        a = self.project("a", [("m", 1, True), ("m", 2, True)])
        self.rule(5)
        said = []
        self.assertEqual(wl.measure([a[0]], [a[1]], [("J", lambda *x: {"cases": [{"case": 1, "rules": [1]}]})], said.append, 100), 0)
        self.assertEqual((self.effect(a)["state"], len(said)), ("new", 1))
        self.assertEqual(wl.measure([a[0]], [a[1]], [("J", lambda *x: {}), *self.judge_says({"1"})], said.append, 100), 1)     # the next judge
        self.assertEqual(self.effect(a)["before"], [1, 2])

    def test_a_changed_text_is_measured_from_now(self):
        a = self.project("a", [("m", 1, True), ("m", 11, True)])
        self.rule(5)
        wl.measure([a[0]], [a[1]], self.judge_says({"1", "11"}), now=100)
        wl.act("r", "edit", "Se  testen fejle.")        # only the punctuation
        self.assertEqual(self.effect(a)["after"], [1, 1])
        wl.act("r", "edit", "Ødelæg koden, og se testen fejle")
        self.assertEqual(self.effect(a)["state"], "new")
        self.assertGreater(wl.load()[0]["since"], 5)

    def test_a_rule_for_reverse_engineering_counts_only_such_tasks(self):
        a = self.project("a", [("m", 1, True), ("m", 2, True)])
        a[0]["milestones"][0]["tasks"][0]["prompt"] = "Kig i firmware"
        self.rule(5, only="reverse")
        wl.measure([a[0]], [a[1]], self.judge_says({"1", "2"}), now=100)
        self.assertEqual(self.effect(a)["before"], [1, 1])

    def test_the_run_measures_and_never_stops_for_it(self):
        a = self.project("a", [("m", 1, True)])
        logs = self.dir / "p" / ".orch" / "logs"
        logs.parent.mkdir(parents=True)
        a[1].rename(logs)
        self.rule(5)
        st, web = SimpleNamespace(dir=self.dir), SimpleNamespace(projects=lambda d: [("id", self.dir / "p")], read_plan=lambda d: a[0])
        with mock.patch.multiple(orchestrator, _webview=lambda: web, score_judges=lambda *x: self.judge_says({"1"}), say=mock.Mock()):
            with mock.patch.dict(orchestrator.os.environ, {"ORCH_WORKER_LESSONS": "0"}):
                orchestrator.measure_lessons(st)
                self.assertNotIn("checked", wl.load()[0])
            with mock.patch.dict(orchestrator.os.environ, {"ORCH_WORKER_LESSONS": ""}):
                orchestrator.measure_lessons(st)
                self.assertEqual(wl.load()[0]["hits"], ["M1.T1@2"])
                with mock.patch.object(wl, "measure", side_effect=OSError("x")):
                    orchestrator.measure_lessons(st)

    def test_sent_back_also_when_fixed_at_once(self):
        ws = wl.worker_score
        note = {"severity": "important", "about": "product", "problem": "x"}
        for t, back in (({"test_review_retry": True}, True), ({"review_notes": [note]}, True), ({"_test_review": {"sig": "x"}}, False),
                        ({"review_notes": [{**note, "about": "documentation"}, {**note, "severity": "minor"}]}, False)):
            self.assertEqual(ws.sent_back(t), back, t)

    def test_asked_again_when_no_judge_answered(self):
        a = self.project("a", [("m-64k", 1, True), ("m-64k", 2, True)], [("m-64k", 3, True)])
        logs = self.dir / "p" / ".orch" / "logs"      # where the run looks for a project's logs
        logs.parent.mkdir(parents=True)
        a[1].rename(logs)
        st = SimpleNamespace(dir=self.dir, logs=logs, data={}, save=mock.Mock())
        web = SimpleNamespace(projects=lambda d: [("id", self.dir / "p")], read_plan=lambda d: a[0])
        judge = mock.Mock(side_effect=RuntimeError("ikke logget ind"))
        with mock.patch.multiple(orchestrator, _webview=lambda: web, score_judges=lambda *x: [("J", judge)], say=mock.Mock()), \
                mock.patch.dict(orchestrator.os.environ, {"ORCH_WORKER_LESSONS": ""}):
            orchestrator.suggest_lessons(st, None, a[0]["milestones"][0])
            self.assertEqual(st.data["lessons_retry"], {"m": ["reviews"]})
            judge.side_effect = None
            judge.return_value = {"rules": []}      # an empty answer is an answer
            orchestrator.suggest_lessons(st, None, None)
        self.assertEqual(st.data["lessons_retry"], {})

    def test_the_run_asks_once_per_milestone(self):
        a = self.project("a", [("m-64k", 1, True), ("other", 2, False)])
        st, m = SimpleNamespace(dir=self.dir, logs=a[1], save=mock.Mock()), a[0]["milestones"][0]
        web = SimpleNamespace(projects=lambda d: [("id", self.dir)], read_plan=lambda d: a[0])
        with mock.patch.multiple(orchestrator, _webview=lambda: web, score_judges=lambda *x: [], say=mock.Mock()), \
                mock.patch.dict(orchestrator.os.environ, {"ORCH_WORKER_LESSONS": ""}), mock.patch.object(wl, "suggest", return_value=[]) as s:
            orchestrator.suggest_lessons(st, None, m)
            self.assertEqual([(c[0][0], c[0][6]) for c in s.call_args_list], [("m", ["reviews"])])
            orchestrator.suggest_lessons(st, {"workers": [{"model": "m-64k", "bad": ["x"]}]}, m)
            self.assertEqual(s.call_args[0][6], ["scores"])
        st.save.assert_called_once()


class RulesPage(unittest.TestCase):
    def test_the_page_knows_which_model_is_at_work(self):
        with tempfile.TemporaryDirectory() as d:
            logs = Path(d) / "logs"
            logs.mkdir()
            self.assertEqual(webview.orch_info(Path(d))["model_now"], "")
            for i, model in enumerate(("hy4-flash", "qwen4-35b-64k")):
                (logs / f"M1.T{i}-0.prompt.txt").write_text("p", encoding="utf-8")
                os.utime(logs / f"M1.T{i}-0.prompt.txt", (1000 + i, 1000 + i))
                (logs / f"M1.T{i}-0.context.json").write_text(json.dumps({"worker": "dsh", "model": model}), encoding="utf-8")
            info = webview.orch_info(Path(d))
        self.assertEqual((info["model_now"], info["lessons_max"]), ("qwen4-35b", wl.MAX_ACTIVE))


if __name__ == "__main__":
    unittest.main()
