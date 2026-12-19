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


class ProcImageTest(unittest.TestCase):
    def test_own_process_is_python_and_dead_pid_is_empty(self):
        img = wv.proc_image(wv.os.getpid())
        self.assertIn("python", Path(img).name.lower())
        self.assertEqual(wv.proc_image(999999), "")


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


class CloudProviderViewTest(unittest.TestCase):
    def test_cloud_balance_never_calls_api_with_nvidia_config(self):
        cfg = {"provider": "nvidia", "label": "NVIDIA", "base_url": "https://integrate.api.nvidia.com/v1",
               "key": "nvapi-test", "is_deepseek": False}
        with mock.patch.object(wv, "_http_json", side_effect=AssertionError("must not call DeepSeek")):
            self.assertIsNone(wv._cloud_balance(cfg))

    def test_cloud_balance_uses_deepseek_endpoint_in_deepseek_mode(self):
        cfg = {"provider": "deepseek", "label": "DeepSeek", "base_url": "https://api.deepseek.com",
               "key": "sk-test", "is_deepseek": True}
        seen = {}

        def fake(url, headers=None, timeout=4):
            seen["url"], seen["auth"] = url, (headers or {}).get("Authorization")
            return {"is_available": True, "balance_infos": [{"currency": "USD", "total_balance": "12.5"}]}

        with mock.patch.object(wv, "_http_json", side_effect=fake):
            bal = wv._cloud_balance(cfg)
        self.assertEqual(seen["url"], "https://api.deepseek.com/user/balance")
        self.assertEqual(seen["auth"], "Bearer sk-test")
        self.assertEqual(bal["amount"], 12.5)

    def test_model_ids_and_defaults_come_from_configured_endpoint(self):
        cfg = {"provider": "nvidia", "label": "NVIDIA", "base_url": "https://integrate.api.nvidia.com/v1",
               "key": "nvapi-test", "is_deepseek": False, "planner_model": "qwen/qwen4-35b-a3b",
               "cloud_model": "qwen/qwen4-35b-a3b", "max_tokens": 16384}
        seen = []

        def fake(url, headers=None, timeout=4):
            seen.append((url, (headers or {}).get("Authorization")))
            if url.endswith("/models"):
                return {"data": [{"id": "qwen/qwen4-35b-a3b"}, {"id": "moonshotai/kimi-k3.1-pro"}]}
            if url.endswith("/api/tags") or url.endswith("/api/ps"):
                return {"models": []}
            raise AssertionError(url)

        old = wv._DS_CACHE.copy()
        wv._DS_CACHE.update(t=0, ids=[], sig="")
        try:
            with mock.patch.object(wv, "cloud_config", return_value=cfg), \
                 mock.patch.object(wv, "_http_json", side_effect=fake), \
                 mock.patch.object(wv, "_dsh_models", return_value=([], "")), \
                 mock.patch.object(wv, "system_info", return_value={"gpu": {"memt": 16.0}}):
                opts = wv.settings_options()
        finally:
            wv._DS_CACHE.update(old)
        urls = [u for u, _ in seen]
        self.assertIn("https://integrate.api.nvidia.com/v1/models", urls)
        self.assertNotIn("https://api.deepseek.com/models", urls)
        self.assertEqual(opts["deepseek"], ["qwen/qwen4-35b-a3b", "moonshotai/kimi-k3.1-pro"])
        self.assertEqual(opts["cloud_provider"], "nvidia")
        self.assertEqual(opts["cloud_label"], "NVIDIA")
        self.assertEqual(opts["cloud_defaults"], {"deepseek_model": "qwen/qwen4-35b-a3b",
                                                  "cloud_model": "qwen/qwen4-35b-a3b"})

    def test_default_deepseek_mode_unchanged(self):
        cfg = {"provider": "deepseek", "label": "DeepSeek", "base_url": "https://api.deepseek.com",
               "key": "sk-test", "is_deepseek": True, "planner_model": "", "cloud_model": "",
               "max_tokens": 131072}
        seen = []

        def fake(url, headers=None, timeout=4):
            seen.append((url, (headers or {}).get("Authorization")))
            if url.endswith("/models"):
                return {"data": [{"id": "deepseek-flash"}, {"id": "deepseek-v4-pro"}]}
            if url.endswith("/api/tags") or url.endswith("/api/ps"):
                return {"models": []}
            raise AssertionError(url)

        old = wv._DS_CACHE.copy()
        wv._DS_CACHE.update(t=0, ids=[], sig="")
        try:
            with mock.patch.object(wv, "cloud_config", return_value=cfg), \
                 mock.patch.object(wv, "_http_json", side_effect=fake), \
                 mock.patch.object(wv, "_dsh_models", return_value=([], "")), \
                 mock.patch.object(wv, "system_info", return_value={"gpu": {"memt": 16.0}}):
                opts = wv.settings_options()
        finally:
            wv._DS_CACHE.update(old)
        self.assertIn(("https://api.deepseek.com/models", "Bearer sk-test"), seen)
        self.assertEqual(opts["deepseek"], ["deepseek-flash", "deepseek-v4-pro"])
        self.assertEqual(opts["cloud_provider"], "deepseek")
        self.assertEqual(opts["cloud_label"], "DeepSeek")
        self.assertEqual(opts["cloud_defaults"], {"deepseek_model": "", "cloud_model": ""})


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


class BenchProviderTest(unittest.TestCase):
    def _start(self, body):
        with tempfile.TemporaryDirectory(prefix="orch_bench_") as td, \
             mock.patch.object(wv, "BENCH_DIR", Path(td)), \
             mock.patch.object(wv, "pid_alive", return_value=False), \
             mock.patch.object(wv.subprocess, "Popen") as popen:
            popen.return_value.pid = 12345
            code, msg = wv.bench_start(body)
        return code, msg, (popen.call_args[0][0] if popen.called else None)

    def test_cloud_models_with_slash_are_accepted_for_planner_and_worker(self):
        code, msg, cmd = self._start({"type": "planner", "kind": "deepseek",
                                      "model": "qwen/qwen4-35b-a3b", "cases": "quick"})
        self.assertEqual(code, 200, msg)
        self.assertIn("--model", cmd)
        self.assertIn("qwen/qwen4-35b-a3b", cmd)
        code, msg, cmd = self._start({"type": "worker", "kind": "cloud",
                                      "model": "moonshotai/kimi-k3.1-pro", "cases": "quick"})
        self.assertEqual(code, 200, msg)
        self.assertIn("--model", cmd)
        self.assertIn("moonshotai/kimi-k3.1-pro", cmd)

    def test_invalid_cloud_model_name_is_rejected(self):
        code, msg, cmd = self._start({"type": "planner", "kind": "deepseek",
                                      "model": "bad model!", "cases": "quick"})
        self.assertEqual(code, 400)
        self.assertIsNone(cmd)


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
