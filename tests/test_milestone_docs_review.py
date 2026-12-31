"""Three fixes from the audit of a long run:
1. Standing instructions in .orch/USER_NOTE.txt (the web page's 🧭) reach the planner.
2. The milestone review does not blame the milestone for commits made outside the orchestrator.
3. The closing documentation step replaces the milestone's section in analyse.md (no
   duplicates) and runs the milestone's doc gate again, undoing what breaks it."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import orchestrator  # noqa: E402
import webview  # noqa: E402


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          encoding="utf-8", check=True).stdout.strip()


def make_repo(root):
    git(root, "init", "-q")
    git(root, "config", "user.email", "t@example.invalid")
    git(root, "config", "user.name", "t")
    git(root, "config", "core.autocrlf", "false")


def make_state(root, data=None):
    d = root / ".orch"
    (d / "logs").mkdir(parents=True, exist_ok=True)
    return SimpleNamespace(proj=root, dir=d, logs=d / "logs",
                           data=data or {"goal": "Et mål", "milestones": []}, save=lambda: None)


class UserNoteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_file_is_read(self):
        st = make_state(self.root)
        (st.dir / "USER_NOTE.txt").write_text("\ufeffFjern ALDRIG PWA-undtagelsen.\n", encoding="utf-8")
        note = orchestrator.user_note(st)
        self.assertIn("NOTE FROM THE USER", note)
        self.assertIn("Fjern ALDRIG PWA-undtagelsen.", note)
        self.assertNotIn("\ufeff", note)

    def test_plan_json_still_works(self):
        st = make_state(self.root, {"goal": "g", "milestones": [], "user_note": "Kun stdlib."})
        self.assertIn("Kun stdlib.", orchestrator.user_note(st))

    def test_both_are_merged_and_a_copy_is_used_once(self):
        st = make_state(self.root, {"goal": "g", "milestones": [], "user_note": "Regel B."})
        (st.dir / "USER_NOTE.txt").write_text("Regel A.", encoding="utf-8")
        note = orchestrator.user_note(st)
        self.assertIn("Regel A.", note)
        self.assertIn("Regel B.", note)
        st.data["user_note"] = "Regel A."          # plan.json holds a copy of the file
        self.assertEqual(orchestrator.user_note(st).count("Regel A."), 1)

    def test_empty_gives_nothing(self):
        self.assertEqual(orchestrator.user_note(make_state(self.root)), "")

    def test_web_page_saves_and_clears_the_file(self):
        make_repo(self.root)
        st = make_state(self.root)
        self.assertEqual(webview.user_note_save(st.dir, "  Lav altid git commit.  "), "Lav altid git commit.")
        self.assertEqual(webview.user_note(st.dir).strip(), "Lav altid git commit.")
        self.assertIn("Lav altid git commit.", orchestrator.user_note(st))
        self.assertIn(".orch/USER_NOTE*", (self.root / ".git" / "info" / "exclude").read_text(encoding="utf-8"))
        webview.user_note_save(st.dir, "")
        self.assertFalse((st.dir / "USER_NOTE.txt").exists())

    def test_project_state_shows_it(self):
        st = make_state(self.root)
        (st.dir / "USER_NOTE.txt").write_text("Puls i grøn HundePuls-stil.", encoding="utf-8")
        self.assertEqual(webview.project_state(st.dir)["user_note"], "Puls i grøn HundePuls-stil.")


class FakeReviewer:
    def __init__(self):
        self.calls = []

    def review(self, st, what, system, user, schema):
        self.calls.append((system, user))
        return {"summary": "ok", "findings": []}


class MilestoneReviewForeignCommitsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        make_repo(self.root)
        (self.root / "app.py").write_text("x = 1\n", encoding="utf-8")
        (self.root / "dash.js").write_text("color = 'red'\n", encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "start")
        self.base = git(self.root, "rev-parse", "HEAD")
        # The milestone's task commit ...
        (self.root / "app.py").write_text("x = 2\n", encoding="utf-8")
        git(self.root, "commit", "-q", "-am", "M1.T1: ret app\n\nAutomatisk commit fra orchestrator (test bestået).")
        # ... and the user's own commits made by hand while it ran.
        (self.root / "dash.js").write_text("color = 'green'  // HundePuls\n", encoding="utf-8")
        git(self.root, "commit", "-q", "-am", "Dashboard: pulskurve i HundePuls-stil")
        (self.root / "app.py").write_text("x = 2\ny = 3\n", encoding="utf-8")
        git(self.root, "commit", "-q", "-am", "Brugerens rettelse i app")
        self.m = {"title": "M1 – Test", "rationale": "r", "base": self.base,
                  "tasks": [{"id": "M1.T1", "status": "done", "title": "ret app", "done_when": "x"}]}
        self.st = make_state(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_split_own_and_foreign(self):
        own, foreign = orchestrator.milestone_commits(self.st, self.m, self.base)
        self.assertEqual([s for _, s, _ in own], ["M1.T1: ret app"])
        self.assertEqual([s for _, s, _ in foreign],
                         ["Dashboard: pulskurve i HundePuls-stil", "Brugerens rettelse i app"])
        self.assertEqual(foreign[0][2], ["dash.js"])

    def test_review_leaves_out_and_labels_foreign_commits(self):
        rv = FakeReviewer()
        (self.st.dir / "USER_NOTE.txt").write_text("Pulskurven skal være grøn.", encoding="utf-8")
        with mock.patch.object(orchestrator, "REVIEWER", rv), \
                mock.patch.object(orchestrator, "REVIEW_MILESTONE", True), \
                mock.patch.object(orchestrator, "say"), mock.patch("builtins.print"):
            orchestrator.review_milestone(self.st, self.m)
        system, user = rv.calls[0]
        self.assertIn("BRUGERENS EGNE COMMITS", system)
        head, diff = user.split("# DIFF\n", 1)
        self.assertIn("# BRUGERENS EGNE COMMITS", head)
        self.assertIn("Dashboard: pulskurve i HundePuls-stil", head)
        self.assertIn("Udeladt af diffen", head)
        self.assertIn("Pulskurven skal være grøn.", head)      # standing instructions too
        self.assertNotIn("dash.js b/dash.js", diff)              # only the user changed it
        self.assertIn("app.py", diff)                            # the milestone changed it ...
        self.assertIn("OBS: app.py er også ændret i brugerens egne commits", diff)   # ... and the user

    def test_no_foreign_commits_no_section(self):
        git(self.root, "reset", "-q", "--hard", "HEAD~2")
        rv = FakeReviewer()
        with mock.patch.object(orchestrator, "REVIEWER", rv), \
                mock.patch.object(orchestrator, "REVIEW_MILESTONE", True), \
                mock.patch.object(orchestrator, "say"), mock.patch("builtins.print"):
            orchestrator.review_milestone(self.st, self.m)
        self.assertNotIn("# BRUGERENS EGNE COMMITS", rv.calls[0][1])


ANALYSE = """# Analyse

## M33 – Forrige (2026-12-20)
gammel M33-tekst

## M34 – Første kopi (2026-12-20)
rækkefølge er tjekket

## M34.T2 – Delafsnit
bliver stående

## Nøgletal
tal

## M34 – Anden kopi (2026-12-20)
dublet

## M340 – Ikke denne
bliver også stående
"""


class SectionReplaceTest(unittest.TestCase):
    m = {"title": "M34 – Ret ting", "tasks": [{"id": "M34.T1"}]}

    def test_key(self):
        self.assertEqual(orchestrator.milestone_key(self.m), "M34")
        self.assertEqual(orchestrator.milestone_key({"title": "Uden nummer", "tasks": [{"id": "M7.T1"}]}), "M7")

    def test_replaces_all_copies_in_place_of_the_first(self):
        out = orchestrator.replace_milestone_section(ANALYSE, self.m, "## M34 – Ny (2026-12-20)\nny tekst\n")
        self.assertEqual(out.count("## M34 "), 1)
        self.assertNotIn("dublet", out)
        self.assertNotIn("Første kopi", out)
        for keep in ("## M33 – Forrige", "## M34.T2 – Delafsnit", "## Nøgletal", "## M340 – Ikke denne",
                     "bliver også stående"):
            self.assertIn(keep, out)
        self.assertLess(out.index("## M33"), out.index("## M34 – Ny"))
        self.assertLess(out.index("## M34 – Ny"), out.index("## M34.T2"))
        # Running the step again changes nothing (idempotent).
        self.assertEqual(orchestrator.replace_milestone_section(out, self.m, "## M34 – Ny (2026-12-20)\nny tekst\n"), out)

    def test_appends_when_missing(self):
        out = orchestrator.replace_milestone_section("# Analyse\n", {"title": "M35 – X"}, "## M35 – X\nt")
        self.assertTrue(out.endswith("# Analyse\n\n## M35 – X\nt\n"))

    def test_heading_is_forced(self):
        fixed = orchestrator.fix_section_heading(self.m, "### Milepælen\ntekst")
        self.assertTrue(fixed.startswith("## M34 – Ret ting ("))
        self.assertTrue(orchestrator.fix_section_heading(self.m, "ren tekst").startswith("## M34 – Ret ting ("))


DOC_CHECK = r'''import sys
t = open("analyse.md", encoding="utf-8").read()
heads = [l for l in t.splitlines() if l.startswith("## M1 ")]
sys.exit(0 if len(heads) == 1 and "rækkefølge" in t else 1)
'''


class SummarizeDocGateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        make_repo(self.root)
        (self.root / "check_doc.py").write_text(DOC_CHECK, encoding="utf-8")
        self.old = "# Analyse\n\n## M1 – Test (2026-12-20)\nrækkefølge er tjekket\n"
        (self.root / "analyse.md").write_text(self.old, encoding="utf-8")
        (self.root / "HANDOVER.md").write_text("# Handover\n", encoding="utf-8")
        (self.root / ".gitignore").write_text(".orch/\n", encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "M1.T1: dok")
        self.st = make_state(self.root)
        exe = sys.executable.replace("'", "''")
        self.m = {"title": "M1 – Test", "rationale": "r", "status": "approved",
                  "tasks": [{"id": "M1.T1", "status": "done", "title": "dok", "done_when": "x",
                             "test": f"& '{exe}' check_doc.py", "files": ["analyse.md", "HANDOVER.md"]}]}

    def tearDown(self):
        self.tmp.cleanup()

    def run_summary(self, section, handover="ny", updates=(), steps=""):
        answer = {"analyse_section": section, "handover_section": handover, "handover_updates": list(updates),
                  "next_steps": steps}
        with mock.patch.object(orchestrator, "pcall", return_value=answer) as pc, \
                mock.patch.object(orchestrator, "say"), \
                mock.patch.object(orchestrator, "notify") as nt, \
                mock.patch.object(orchestrator, "wishes_done"):
            orchestrator.summarize_milestone(self.st, None, self.m)
        return pc, nt

    def test_good_section_replaces_instead_of_appending(self):
        pc, nt = self.run_summary("## M1 – Test (2026-12-20)\nrækkefølge og mere\n")
        text = (self.root / "analyse.md").read_text(encoding="utf-8")
        self.assertEqual(text.count("## M1 "), 1)
        self.assertIn("rækkefølge og mere", text)
        self.assertEqual(self.m["doc_gate"], {"ok": True, "failed": [], "note": ""})
        nt.assert_not_called()
        self.assertEqual(self.m["status"], "done")
        self.assertIn("M1 – Test: dokumentation", git(self.root, "log", "-1", "--format=%s"))
        # The planner saw the existing section, so it can keep its key terms.
        self.assertIn("rækkefølge er tjekket", pc.call_args[0][3])

    def test_section_that_breaks_the_gate_is_undone(self):
        pc, nt = self.run_summary("## M1 – Test (2026-12-20)\nomskrevet uden nøgleordet\n")
        self.assertEqual((self.root / "analyse.md").read_text(encoding="utf-8"), self.old)
        self.assertRegex((self.root / "HANDOVER.md").read_text(encoding="utf-8"),
                         r"\A# Handover\n\n## M1 – Test \([\d-]+\)\n\nny\n\Z")
        self.assertTrue(self.m["doc_gate"]["ok"])
        self.assertEqual(self.m["doc_gate"]["failed"], ["M1.T1"])
        self.assertIn("analyse.md urørt", self.m["doc_gate"]["note"])
        nt.assert_called_once()
        self.assertIn("Doc-gate: analyse.md urørt", git(self.root, "log", "-1", "--format=%B"))

    def flaky(self, fails):
        """The task's test reads analyse.md but fails the first `fails` times, whatever it says; counts its runs."""
        (self.root / "check_doc.py").write_text(
            "import pathlib, sys\npathlib.Path('analyse.md').read_text(encoding='utf-8')\np = pathlib.Path('.orch/runs')\nn = int(p.read_text()) + 1 if p.exists() else 1\n"
            f"p.write_text(str(n))\nsys.exit(1 if n <= {fails} else 0)\n", encoding="utf-8")
        return lambda: int((self.root / ".orch" / "runs").read_text())

    def test_a_test_that_fails_once_does_not_cost_the_new_text(self):
        runs = self.flaky(1)
        _, nt = self.run_summary("## M1 – Test (2026-12-20)\nen ny tekst\n")
        self.assertIn("en ny tekst", (self.root / "analyse.md").read_text(encoding="utf-8"))
        self.assertEqual(self.m["doc_gate"], {"ok": True, "failed": [], "note": ""})
        self.assertEqual(runs(), 2)
        nt.assert_not_called()

    def test_only_one_more_try_and_none_while_undoing(self):
        runs = self.flaky(99)
        self.run_summary("## M1 – Test (2026-12-20)\nen ny tekst\n")
        self.assertEqual(runs(), 2 + 3)                         # the three older texts are tried once each
        self.assertFalse(self.m["doc_gate"]["ok"])
        self.st.data["milestones"] = [self.m]
        told = orchestrator.last_review(self.st)               # and the planner of the next milestone gets to know
        self.assertIn("RED TEST", told)
        self.assertIn("M1.T1", told)
        self.assertIn("en ny tekst", (self.root / "analyse.md").read_text(encoding="utf-8"))   # not the text's fault

    def test_a_red_test_that_never_reads_the_docs_keeps_the_new_text(self):
        (self.root / "check_doc.py").write_text(
            "import pathlib, sys\np = pathlib.Path('.orch/runs')\nn = int(p.read_text()) + 1 if p.exists() else 1\n"
            "p.write_text(str(n))\nsys.exit(1)\n", encoding="utf-8")
        _, nt = self.run_summary("## M1 – Test (2026-12-20)\nen ny tekst\n", handover="ny overlevering")
        self.assertEqual(int((self.root / ".orch" / "runs").read_text()), 2)   # its retry, but no undo rounds
        self.assertIn("en ny tekst", (self.root / "analyse.md").read_text(encoding="utf-8"))
        self.assertIn("ny overlevering", (self.root / "HANDOVER.md").read_text(encoding="utf-8"))
        self.assertFalse(self.m["doc_gate"]["ok"])
        self.assertIn("dokumentationen er ikke årsagen", self.m["doc_gate"]["note"])
        nt.assert_called_once()

    def gate_of_three(self, red):
        """A gate of A, B and C, where red(id, analyse, handover) says which are red. Returns the order they ran in."""
        self.m["tasks"] = [{"id": i, "status": "done", "title": i, "done_when": "x", "test": i, "files": ["x.py"]} for i in "ABC"]
        ran = []

        def exec_test(st, t, tag, cancel=None):
            ran.append(t["id"])
            texts = [(self.root / f).read_text(encoding="utf-8") for f in ("analyse.md", "HANDOVER.md")]
            return not red(t["id"], *texts), ""
        with mock.patch.object(orchestrator, "exec_test", exec_test):
            self.run_summary("## M1 – Test (2026-12-20)\nny analyse\n", handover="ny overlevering")
        return "".join(ran)

    def test_undoing_runs_the_red_test_first(self):
        ran = self.gate_of_three(lambda i, a, h: i == "C")          # red whatever the text says
        self.assertEqual(ran, "ABCC" + "C" * 3)                     # not A and B again for each older text
        self.assertEqual(self.m["doc_gate"]["failed"], ["C"])
        self.assertFalse(self.m["doc_gate"]["ok"])

    def test_the_whole_gate_runs_before_an_older_text_is_accepted(self):
        ran = self.gate_of_three(lambda i, a, h: i == "C" and "ny overlevering" in h)
        self.assertEqual(ran, "ABCC" + "C" + "CAB")                 # HANDOVER.md was to blame: C is green, then A and B too
        self.assertTrue(self.m["doc_gate"]["ok"])
        self.assertIn("HANDOVER.md urørt", self.m["doc_gate"]["note"])
        self.assertIn("ny analyse", (self.root / "analyse.md").read_text(encoding="utf-8"))

    def test_a_test_that_turns_red_while_undoing_also_runs_first(self):
        ran = self.gate_of_three(lambda i, a, h: i == ("B" if "ny analyse" not in a else "C"))
        self.assertEqual(ran, "ABCC" + "CAB" + "BC" + "B")
        self.assertFalse(self.m["doc_gate"]["ok"])

    def test_the_clock_writes_once_a_minute_and_never_stops_the_test(self):
        t, said = [1000.0], []
        with mock.patch.object(orchestrator.time, "time", lambda: t[0]), mock.patch.object(orchestrator, "say", said.append):
            tick = orchestrator.gate_clock("M1.T1")
            for _ in range(185):                                # asked once a second
                t[0] += 1
                self.assertFalse(tick())
        self.assertEqual(said, [f"  kører testen fra M1.T1 · {n} min af op til {orchestrator.TEST_TIMEOUT_MIN} min" for n in (1, 2, 3)])

    def test_a_long_test_is_seen_in_the_log_both_times(self):
        (self.root / "check_doc.py").write_text("import sys, time\nprint('slut')\ntime.sleep(2.5)\nsys.exit(1)\n", encoding="utf-8")
        said, clock = [], orchestrator.gate_clock
        with mock.patch.object(orchestrator, "gate_clock", lambda i: clock(i, every=0.5)), mock.patch.object(orchestrator, "say", said.append):
            self.assertEqual(orchestrator.run_doc_gate(self.st, self.m, "doktjek", again=True), ["M1.T1"])
        again = next(i for i, x in enumerate(said) if "kører den én gang til" in x)
        for part in (said[:again], said[again:]):
            self.assertTrue(any("kører testen fra M1.T1" in x for x in part), said)
        self.assertIn("slut", (self.root / ".orch" / "logs" / "M1.T1-0.doktjek-igen.txt").read_text(encoding="utf-8"))   # its output is kept

    def test_gate_off(self):
        with mock.patch.object(orchestrator, "DOC_GATE", False):
            self.run_summary("## M1 – Test (2026-12-20)\nuden nøgleordet\n")
        self.assertNotIn("doc_gate", self.m)
        self.assertIn("uden nøgleordet", (self.root / "analyse.md").read_text(encoding="utf-8"))

    def test_doc_gate_tasks(self):
        m = {"tasks": [{"id": "A", "status": "done", "test": "a", "files": ["x.py"]},
                       {"id": "B", "status": "done", "test": "b", "files": ["analyse.md"]},
                       {"id": "C", "status": "skipped", "test": "c", "files": ["HANDOVER.md"]},
                       {"id": "D", "status": "done", "test": "d", "files": ["tests/t.py"]}]}
        # The whole gate: doc tasks first, the last task (combined gate) last, skipped ones out.
        self.assertEqual([t["id"] for t in orchestrator.doc_gate_tasks(m)], ["B", "A", "D"])

    def test_other_milestones_handover_sections_are_kept_word_for_word(self):
        old = ("# Handover\n\n## M0 – Før (2026-12-19)\nIngen medicinske påstande.\n\n"
               "## M1 – Test (2026-12-20)\ngammel\n")
        (self.root / "HANDOVER.md").write_text(old, encoding="utf-8")
        self.run_summary("## M1 – Test (2026-12-20)\nrækkefølge og mere\n", handover="## M1 – Test (2026-12-20)\nny status",
                         updates=[{"heading": "## M0 – Før (2026-12-19)", "content": "Ingen affirmative påstande."}])
        text = (self.root / "HANDOVER.md").read_text(encoding="utf-8")
        self.assertIn("Ingen medicinske påstande.", text)
        self.assertNotIn("affirmative", text)
        self.assertIn("ny status", text)          # the current milestone's part may change
        self.assertNotIn("gammel", text)

    def test_only_what_changed_is_written_and_next_steps_come_last(self):
        old = ("# Handover\nIntro.\n\n## Status\nM0 kører\n\n## Næste 3 skridt\n1. gammelt\n\n"
               "## Fra brugeren\nRør ikke.\n")
        (self.root / "HANDOVER.md").write_text(old, encoding="utf-8")
        self.run_summary("## M1 – Test (2026-12-20)\nrækkefølge\n", steps="## Næste 3 skridt\n1. nyt",
                         updates=[{"heading": "## Status", "content": "## Status\nM1 kører"},
                                  {"heading": "## Findes ikke", "content": "x"}])
        text = (self.root / "HANDOVER.md").read_text(encoding="utf-8")
        self.assertIn("## Status\nM1 kører\n", text)
        self.assertIn("## Fra brugeren\nRør ikke.\n", text)
        self.assertNotIn("Findes ikke", text)
        self.assertEqual(text.count("## Næste 3 skridt"), 1)
        self.assertTrue(text.endswith("## Næste 3 skridt\n1. nyt\n"))

    def test_whole_gate_runs_after_the_doc_step(self):
        # A non-doc task's test guards an older text in HANDOVER.md outside any milestone section.
        (self.root / "check_intro.py").write_text(
            'import sys\nsys.exit(0 if "Ingen medicinske" in open("HANDOVER.md", encoding="utf-8").read() else 1)\n',
            encoding="utf-8")
        (self.root / "HANDOVER.md").write_text("# Handover\nIngen medicinske påstande.\n", encoding="utf-8")
        exe = sys.executable.replace("'", "''")
        self.m["tasks"].append({"id": "M1.T2", "status": "done", "title": "gate", "done_when": "x",
                                "test": f"& '{exe}' check_intro.py", "files": ["check_intro.py"]})
        (self.root / "HANDOVER.md").write_text("# Handover\n\n## Regler\nIngen medicinske påstande.\n", encoding="utf-8")
        self.run_summary("## M1 – Test (2026-12-20)\nrækkefølge og mere\n",
                         updates=[{"heading": "## Regler", "content": "Ingen affirmative påstande."}])
        self.assertIn("Ingen medicinske", (self.root / "HANDOVER.md").read_text(encoding="utf-8"))
        self.assertIn("rækkefølge og mere", (self.root / "analyse.md").read_text(encoding="utf-8"))
        self.assertEqual(self.m["doc_gate"]["failed"], ["M1.T2"])
        self.assertIn("HANDOVER.md urørt", self.m["doc_gate"]["note"])


if __name__ == "__main__":
    unittest.main()
