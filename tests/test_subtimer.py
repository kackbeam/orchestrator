"""DEBUG subtimer: delete this file together with the timer in webview.py."""
import datetime, sys, unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import webview


class SubTimer(unittest.TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.orch = Path(d.name)
        (self.orch / "logs").mkdir()
        self.log = self.orch / "logs/orchestrator.log"

    def add(self, *lines, end="\n"):
        with open(self.log, "a", encoding="utf-8", newline="") as f:
            f.write("\n".join(lines) + end)

    def calls(self):
        return [(datetime.datetime.fromtimestamp(x["at"]).strftime("%d %H:%M:%S"), x["name"]) for x in webview.subtimer_calls(self.orch)]

    def test_no_log_and_no_subagents(self):
        self.assertEqual(self.calls(), [])
        self.add("===== 2026-12-24 22:00:00 orchestrator startet (pid 1) =====", "[22:00:01] Worker: dsh")
        self.assertEqual(self.calls(), [])

    def test_the_date_is_right_past_midnight_and_after_a_new_start(self):
        self.add("===== 2026-12-24 22:00:00 orchestrator startet (pid 1) =====", "[23:59:00]     🧩 subagent a/Boo startet: Find X",
                 "[00:01:00]     🧩 subagent b/J-Rod startet: Find Y", "===== 2026-12-26 09:00:00 orchestrator startet (pid 2) =====",
                 "[09:05:00]     🧩 subagent c/Boo startet: Find Z")
        self.assertEqual(self.calls(), [("26 09:05:00", "c/Boo"), ("25 00:01:00", "b/J-Rod"), ("24 23:59:00", "a/Boo")])

    def test_only_a_start_by_the_worker_counts(self):
        self.add("===== 2026-12-24 10:00:00 orchestrator startet (pid 1) =====", "[10:01:00]     🧩 subagent spejder/Boo startet: finder stederne",
                 "[10:02:00]     🧩 subagent a/Boo ▸ grep: subagent b startet: x", "[10:03:00]     🧩 subagent a/Boo færdig (0:55 min): x")
        self.assertEqual(self.calls(), [])

    def test_new_lines_are_added_and_only_five_kept(self):
        self.add("===== 2026-12-24 10:00:00 orchestrator startet (pid 1) =====")
        for i in range(7):
            self.add(f"[10:0{i}:00]     🧩 subagent a{i}/Boo startet: x")
            self.assertEqual(self.calls()[0], (f"24 10:0{i}:00", f"a{i}/Boo"))
        self.assertEqual([n for _, n in self.calls()], [f"a{i}/Boo" for i in (6, 5, 4, 3, 2)])

    def test_half_a_line_waits_and_a_new_log_starts_over(self):
        self.add("===== 2026-12-24 10:00:00 orchestrator startet (pid 1) =====", "[10:01:00]     🧩 subagent a/Boo sta", end="")
        self.assertEqual(self.calls(), [])
        self.add("rtet: x")
        self.assertEqual(self.calls(), [("24 10:01:00", "a/Boo")])
        self.log.write_text("===== 2026-12-25 10:00:00 orchestrator startet (pid 1) =====\n", encoding="utf-8")
        self.assertEqual(self.calls(), [])


if __name__ == "__main__":
    unittest.main()
