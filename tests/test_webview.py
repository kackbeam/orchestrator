"""Tests for the Python helpers in webview.py (no server, no network)."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import webview as wv  # noqa: E402


class ReadChunkTest(unittest.TestCase):
    def test_multibyte_char_is_not_cut_in_half(self):
        with tempfile.TemporaryDirectory(prefix="orch_wv_") as td:
            p = Path(td) / "f.txt"
            p.write_bytes(b"a" * 199999 + "æ".encode("utf-8") + b"b" * 10)
            text, pos, reset = wv.read_chunk(p, 0)
            self.assertFalse(reset)
            self.assertNotIn("\ufffd", text)
            self.assertEqual(pos, 199999)
            text2, pos2, reset2 = wv.read_chunk(p, pos)
            self.assertEqual(text2, "æ" + "b" * 10)
            self.assertFalse(reset2)
            self.assertEqual(pos2, p.stat().st_size)

    def test_missing_file(self):
        text, pos, reset = wv.read_chunk(Path(tempfile.gettempdir()) / "orch_no_such_file_xyz", 0)
        self.assertEqual((text, pos, reset), ("", 0, True))


class ParseDiffTest(unittest.TestCase):
    DIFF = ("diff --git a/x.py b/x.py\n"
            "index 111..222 100644\n"
            "--- a/x.py\n"
            "+++ b/x.py\n"
            "@@ -1,3 +1,3 @@\n"
            "--- old comment\n"
            "+++ new comment\n"
            " context\n"
            "diff --git a/b.bin b/b.bin\n"
            "index 1..2 100644\n"
            "Binary files a/b.bin and b/b.bin differ\n")

    def test_headers_dropped_content_kept(self):
        d = wv.parse_diff(self.DIFF)
        self.assertEqual(len(d["files"]), 2)
        f = d["files"][0]
        self.assertIn("--- old comment", f["text"])
        self.assertIn("+++ new comment", f["text"])
        self.assertNotIn("--- a/x.py", f["text"])
        self.assertNotIn("+++ b/x.py", f["text"])
        self.assertNotIn("index ", f["text"])
        self.assertEqual((f["add"], f["del"]), (1, 1))
        self.assertTrue(d["files"][1]["binary"])

    def test_truncation_sets_flag(self):
        d = wv.parse_diff(self.DIFF, limit=10)
        self.assertTrue(d["truncated"])


class QueryTest(unittest.TestCase):
    def test_int_query(self):
        q = {"log_pos": ["abc"], "live_pos": ["12"]}
        self.assertEqual(wv._int_query(q, "log_pos", -1), -1)
        self.assertEqual(wv._int_query(q, "live_pos", -1), 12)
        self.assertEqual(wv._int_query({}, "log_pos", -1), -1)


class LiveTodoTest(unittest.TestCase):
    def test_numbered_plan_parsed(self):
        with tempfile.TemporaryDirectory(prefix="orch_todo_") as td:
            p = Path(td) / "M1.T1-1.live.txt"
            p.write_text("Live: M1.T1 forsøg 1\n"
                         "===== modelkald #1 kl. 10:00:00 (prompt 1 KB) =====\n"
                         "--- tænker ---\n"
                         "1. Ret koden i main.py\n"
                         "2. Kør testen\n"
                         "--- skriver ---\n", encoding="utf-8")
            d = wv.live_todo(p)
            self.assertEqual(d["calls"], 1)
            self.assertIsNotNone(d["plan"])
            texts = [x["t"] for x in d["plan"]["items"]]
            self.assertEqual(texts, ["Ret koden i main.py", "Kør testen"])


class UserNoteTest(unittest.TestCase):
    def test_user_note_is_read_and_exposed_in_state(self):
        with tempfile.TemporaryDirectory(prefix="orch_note_") as td:
            orch = Path(td) / ".orch"
            orch.mkdir()
            self.assertEqual(wv.user_note(orch), "")
            (orch / "USER_NOTE.txt").write_text("brug kun stdlib", encoding="utf-8")
            self.assertEqual(wv.user_note(orch), "brug kun stdlib")
            st = wv.project_state(orch)
            self.assertEqual(st["user_note"], "brug kun stdlib")


class StopReasonStateTest(unittest.TestCase):
    def test_stopped_reason_in_project_state(self):
        with tempfile.TemporaryDirectory(prefix="orch_stop_") as td:
            orch = Path(td) / ".orch"
            orch.mkdir()
            self.assertIsNone(wv.project_state(orch)["stopped"])
            (orch / "STOPPED.json").write_text(json.dumps(
                {"reason": "Målet er nået", "kind": "auto", "at": 1.0}), encoding="utf-8")
            st = wv.project_state(orch)
            self.assertEqual(st["stopped"]["reason"], "Målet er nået")
            self.assertEqual(st["stopped"]["kind"], "auto")

    def _dead_run(self, orch, log_text, pid=999999):
        (orch / "logs").mkdir(parents=True, exist_ok=True)
        (orch / "RUN.json").write_text(json.dumps({"pid": pid, "started": 1.0}), encoding="utf-8")
        (orch / "logs" / "orchestrator.log").write_text(log_text, encoding="utf-8")

    def test_crash_reason_from_log_when_stopped_json_is_missing(self):
        with tempfile.TemporaryDirectory(prefix="orch_stop_") as td:
            orch = Path(td) / ".orch"
            orch.mkdir()
            self._dead_run(orch, "[23:25:48] ✔ M20.T7 bestået og committet\n"
                                 "Traceback (most recent call last):\n"
                                 "  File \"orchestrator.py\", line 1, in <module>\n"
                                 "    main()\n"
                                 "PermissionError: [WinError 5] Access is denied: 'plan.tmp' -> 'plan.json'\n")
            d = wv.project_state(orch)["stopped"]
            self.assertEqual(d["kind"], "error")
            self.assertIn("PermissionError", d["reason"])
            self.assertTrue(d.get("derived"))

    def test_pause_reason_from_log(self):
        with tempfile.TemporaryDirectory(prefix="orch_stop_") as td:
            orch = Path(td) / ".orch"
            orch.mkdir()
            self._dead_run(orch, "[22:14:03] ⏸ Pause (PAUSE-filen fundet og fjernet). "
                                 "Kør 'run' igen for at fortsætte.\n")
            d = wv.project_state(orch)["stopped"]
            self.assertEqual(d["kind"], "user")
            self.assertIn("pause", d["reason"].lower())

    def test_running_or_never_started_has_no_derived_reason(self):
        with tempfile.TemporaryDirectory(prefix="orch_stop_") as td:
            orch = Path(td) / ".orch"
            orch.mkdir()
            self.assertIsNone(wv.project_state(orch)["stopped"])
            self._dead_run(orch, "", pid=wv.os.getpid())
            self.assertIsNone(wv.project_state(orch)["stopped"])


class LineEditTest(unittest.TestCase):
    def test_up_moves_one_step_and_unknown_is_left_alone(self):
        with tempfile.TemporaryDirectory(prefix="orch_line_") as td:
            f = Path(td) / "project-queue.json"
            with mock.patch.object(wv, "LINE_FILE", f):
                wv.line_write({"ids": ["a", "b", "c"], "launched": 0, "last": ""})
                self.assertEqual(wv.line_edit("c", "up")["ids"], ["a", "c", "b"])
                self.assertEqual(wv.line_edit("a", "up")["ids"], ["a", "c", "b"])
                self.assertEqual(wv.line_edit("x", "up")["ids"], ["a", "c", "b"])
                self.assertEqual(wv.line_edit("x", "add")["ids"], ["a", "c", "b", "x"])
                self.assertEqual(wv.line_edit("b", "remove")["ids"], ["a", "c", "x"])


class BenchResultsTest(unittest.TestCase):
    def test_detail_and_delete_parse_json(self):
        with tempfile.TemporaryDirectory(prefix="orch_bench_") as td:
            d = Path(td)
            f = d / "results.jsonl"
            f.write_text('{"id":"abcdef1234","score":50}\n'
                         '{"id": "deadbeef00", "score": 10}\n', encoding="utf-8")
            with mock.patch.object(wv, "BENCH_DIR", d):
                self.assertEqual(wv.bench_detail("abcdef1234")["score"], 50)   # compact json: no space after ":"
                code, _ = wv.bench_delete("abcdef1234")
                self.assertEqual(code, 200)
                self.assertIsNone(wv.bench_detail("abcdef1234"))
                self.assertEqual(wv.bench_detail("deadbeef00")["score"], 10)
                code, _ = wv.bench_delete("abcdef1234")
                self.assertEqual(code, 404)


if __name__ == "__main__":
    unittest.main()
