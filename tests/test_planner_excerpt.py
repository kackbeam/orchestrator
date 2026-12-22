"""The planner reads the newest part of HANDOVER.md and analyse.md, and milestones that only repair are noticed."""
import sys, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import milestone_restart
import orch_common
import orchestrator as o


def document(n=40, size=2000):
    return ("# Handover\nIntro.\n\n## Status\nSTATUS-NU\n\n"
            + "".join(f"## M{i} – Milepæl {i} (2026-12-20)\nfakta-{i}\n{'x' * size}\n\n" for i in range(1, n + 1))
            + "## Nøgletal\ntal\n\n## Næste 3 skridt\n1. NÆSTE-SKRIDT\n")


class Excerpt(unittest.TestCase):
    def test_short_document_is_untouched(self):
        self.assertEqual(o.doc_excerpt("# A\n\n## M1 – x\ny\n", 1000), "# A\n\n## M1 – x\ny\n")

    def test_newest_milestones_status_and_next_steps(self):
        e = o.doc_excerpt(document(), 20000)
        for want in ("Intro.", "STATUS-NU", "NÆSTE-SKRIDT", "fakta-40\n", "fakta-36\n", "## Nøgletal"):
            self.assertIn(want, e)
        for gone in ("fakta-35\n", "fakta-1\n"):
            self.assertNotIn(gone, e)
        self.assertIn("35 ældre eller mindre vigtige afsnit er udeladt", e)
        self.assertLess(e.index("fakta-39\n"), e.index("fakta-40\n"))   # the file's own order
        self.assertLess(len(e), 24000)

    def test_one_huge_section_does_not_push_out_the_rest(self):
        e = o.doc_excerpt(document(6, 200) + "\n## Rådata\n" + "z" * 90000, 20000)
        self.assertIn("fakta-6\n", e)
        self.assertIn("NÆSTE-SKRIDT", e)
        self.assertIn("[afsnittet er afkortet]", e)

    def test_sections_join_to_the_text_and_code_is_not_a_heading(self):
        t = "før\n# A\n```\n# kommentar\n```\n## B\nb"
        self.assertEqual("".join(x for _, x in o.doc_sections(t)), t)
        self.assertEqual([h for h, _ in o.doc_sections(t)], ["", "# A", "## B"])

    def test_the_planner_gets_it(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / ".orch").mkdir()
            (root / "HANDOVER.md").write_text(document(60), encoding="utf-8")
            (root / "analyse.md").write_text(document(60), encoding="utf-8")
            st = SimpleNamespace(proj=root, dir=root / ".orch", data={"goal": "g", "milestones": []})
            c = o.project_context(st, 20000)
        self.assertEqual(c.count("fakta-60\n"), 2)
        self.assertNotIn("fakta-1\n", c)


def ms(*shares, status="done"):
    return [{"title": "M1 – x", "status": status, "tasks": [{"kind": k} for k in s]} for s in shares]


class Repair(unittest.TestCase):
    def test_share(self):
        s = orch_common.repair_share
        self.assertEqual(s({"title": "M4 – Ret M3-reviewpunkter"}), 1.0)
        self.assertEqual(s({"title": "M26 – Fase 6: advarsler, plus ret M25-reviewets punkt"}), 0.5)
        self.assertEqual(s({"title": "M5 – Returnér data som JSON"}), 0.0)
        # what the planner said about the tasks beats the title
        self.assertEqual(s({"title": "M4 – Ret M3-reviewpunkter", "tasks": [{"kind": "product"}, {"kind": "repair"}]}), 0.5)

    def test_streak_counts_only_the_newest_finished_ones(self):
        R, P = ["repair"], ["product"]
        self.assertEqual(orch_common.repair_streak(ms(R, P, R, R) + ms(R, status="approved")), 2)
        self.assertEqual(orch_common.repair_streak(ms(R, R, P)), 0)
        self.assertEqual(orch_common.repair_streak([]), 0)

    def plan(self, milestones):
        st = SimpleNamespace(data={"goal": "g", "milestones": milestones})
        answer = {"goal_complete": False, "title": "M9 – Ret mere", "rationale": "", "wishes": [],
                  "tasks": [{"id": "M9.T1", "kind": "repair"}]}
        with mock.patch.object(o, "project_context", return_value=""), mock.patch.object(o, "say"), \
                mock.patch.object(o, "wishes_proposed"), mock.patch.object(o, "pcall", return_value=answer) as pc:
            m = o.plan_milestone(st, SimpleNamespace(name="x"))
        return st, m, pc.call_args[0][3]

    def test_planner_and_user_are_told_after_two(self):
        st, m, user = self.plan(ms(["repair"], ["repair"]))
        self.assertIn("TOO MUCH REPAIR WORK", user)
        self.assertIn("reparation", o.repair_warning(st, m))
        self.assertEqual(o.repair_warning(st, {"title": "M9 – Ny side", "tasks": [{"kind": "product"}]}), "")

    def test_nobody_is_told_before_that(self):
        st, m, user = self.plan(ms(["product"], ["repair"]))
        self.assertNotIn("TOO MUCH REPAIR WORK", user)
        self.assertEqual(o.repair_warning(st, m), "")

    def test_kind_survives_a_restart_of_the_milestone(self):
        self.assertEqual(milestone_restart.fresh_tasks([{"id": "a", "kind": "repair", "attempts": 3}])[0]["kind"], "repair")


if __name__ == "__main__":
    unittest.main()
