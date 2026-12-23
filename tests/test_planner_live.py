"""Live text from the planner: the live file, Ollama streaming, Claude Code lines and run_capped(on_line)."""
import io, json, os, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import orchestrator as orch
import webview


class Reply(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


class PlannerLiveTest(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = Path(t.name) / "R1" / "P1" / ".orch" / "logs"
        for p in (mock.patch.object(orch, "PLANNER_LIVE_DIR", self.dir), mock.patch.dict(os.environ),
                  mock.patch.object(webview, "BENCH_DIR", Path(t.name) / "none"),
                  mock.patch.object(orch.strata_server, "loaded", return_value=False)):
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop("ORCH_NO_LIVE", None)

    def text(self):
        return "".join(f.read_text(encoding="utf-8") for f in self.dir.glob("*.live.txt"))

    def chunks(self, *rows):
        return mock.patch("urllib.request.urlopen", return_value=Reply("".join(json.dumps(r) + "\n" for r in rows).encode()))

    def test_ollama(self):
        with self.chunks({"message": {"thinking": "hmm"}}, {"message": {"content": '{"a":'}},
                         {"message": {"content": "1}"}}, {"message": {"content": ""}, "done": True, "eval_count": 7}):
            out = orch.ollama_chat({"model": "m"}, 5)
        self.assertEqual((out["message"]["content"], out["eval_count"]), ('{"a":1}', 7))
        self.assertIn("--- tænker ---\nhmm", self.text())
        self.assertIn('--- skriver ---\n{"a":1}', self.text())

    def test_ollama_error_and_cut_off(self):
        for rows in ([{"error": "no memory"}], [{"message": {"content": "{"}}]):
            with self.chunks(*rows):
                self.assertRaises(ValueError, orch.ollama_chat, {"model": "m"}, 5)
        self.assertIn("afbrudt", self.text())

    def test_ollama_without_live(self):
        with mock.patch.object(orch, "PLANNER_LIVE_DIR", None), self.chunks({"message": {"content": "{}"}}) as u:
            self.assertEqual(orch.ollama_chat({"model": "m"}, 5)["message"]["content"], "{}")
        self.assertIs(json.loads(u.call_args[0][0].data)["stream"], False)

    def test_api_stream(self):
        p = orch.DeepSeekPlanner.__new__(orch.DeepSeekPlanner)
        p.key, p.model = "x", "m"
        rows = [{"choices": [{"delta": {"reasoning": "tænk"}}]}, {"choices": [{"delta": {"content": "{}"}, "finish_reason": "stop"}]},
                {"choices": [], "usage": {"completion_tokens": 3}}]
        body = "".join("data: " + json.dumps(r) + "\n\n" for r in rows) + "data: [DONE]\n"
        with mock.patch("urllib.request.urlopen", return_value=Reply(body.encode())):
            out = p._chat({"model": "m"})
        self.assertEqual((out["choices"][0]["message"]["content"], out["usage"]), ("{}", {"completion_tokens": 3}))
        self.assertIn("--- tænker ---\ntænk", self.text())

    def test_claude_lines(self):
        with orch.PlannerLive("Claude") as live:
            for d in ({"thinking": "hm"}, {"partial_json": '{"a"'}, {"partial_json": ":1}"}):
                orch.claude_live_line(live, json.dumps({"type": "stream_event", "event": {"delta": d}}))
            orch.claude_live_line(live, json.dumps({"type": "assistant", "message": {}}))
        self.assertIn('--- skriver ---\n{"a":1}', self.text())

    def test_run_capped_on_line(self):
        seen = []

        def cb(line):
            seen.append(line.strip())
            raise RuntimeError("must not stop the command")
        code = "import sys; print(sys.stdin.read()); print('to')"
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
        self.assertEqual(orch.run_capped([sys.executable, "-c", code], 20, stdin_text="æøå", on_line=cb, env=env)[:2], (0, "æøå\nto\n"))
        self.assertEqual(seen, ["æøå", "to"])
        slow = "import time; print('x', flush=True); time.sleep(30)"
        self.assertEqual(orch.run_capped([sys.executable, "-c", slow], 2, on_line=cb)[0], None)

    def test_page_shows_it(self):
        with mock.patch.object(webview, "BENCH_DIR", self.dir.parents[3] / "bench"):
            root = webview.BENCH_DIR / "runs"
            d = root / "R" / "P1" / ".orch" / "logs"
            with mock.patch.object(orch, "PLANNER_LIVE_DIR", d), orch.PlannerLive("m") as live:
                self.assertTrue(webview.bench_live("R")["waiting"])
                live.add("tænker", "første ord")
                r = webview.bench_live("R")
            self.assertFalse(r["waiting"])
            self.assertIn("første ord", r["text"])
            self.assertFalse(webview.bench_live("R")["waiting"])


if __name__ == "__main__":
    unittest.main()
