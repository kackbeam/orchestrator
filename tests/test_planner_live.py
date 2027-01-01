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
        self.assertIn("===== slut: 3 tokens", self.text())   # the model's own count, not the chunks

    def test_the_count_follows_the_text_when_chunks_carry_many_tokens(self):
        # OpenCode Go sent about ten tokens a chunk: 6.6k chunks were counted while the model wrote 65k tokens
        with orch.PlannerLive("m") as live:
            for _ in range(10):
                live.add("tænker", "x" * 40)
            self.assertEqual(live.n, 100)
            live.add("skriver", "{")   # one token a chunk still counts one each
            self.assertEqual(live.n, 100)
        with orch.PlannerLive("m") as live:
            for _ in range(5):
                live.add("tænker", "a")
            self.assertEqual(live.n, 5)
            live.progress("tænker", 900, 0)   # a real count from the model server wins
            live.add("skriver", "ok")
            self.assertEqual(live.n, 900)

    def test_claude_lines(self):
        with orch.PlannerLive("Claude") as live:
            for d in ({"thinking": "hm"}, {"partial_json": '{"a"'}, {"partial_json": ":1}"}):
                orch.claude_live_line(live, json.dumps({"type": "stream_event", "event": {"delta": d}}))
            orch.claude_live_line(live, json.dumps({"type": "assistant", "message": {}}))
        self.assertIn('--- skriver ---\n{"a":1}', self.text())

    def minute(self, hidden=True, *lines):
        """The log line one minute into a call, after these stream lines from Claude."""
        said = []
        with mock.patch.object(orch, "say", said.append), mock.patch.object(orch, "PLANNER_LABEL", "planlægning"), \
                orch.PlannerLive("Claude opus", hidden=hidden) as live:
            for d in lines:
                live.add(*d)
            live.t0 = live.last = live.t0 - 61
            orch.claude_live_line(live, json.dumps({"type": "system"}))
        return said

    def earlier(self, day, head, end):
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / f"planner-202601{day:02}-120000.live.txt").write_text(f"Live: {head} kl. 12:00:00\n\nsvar\n\n{end}\n", encoding="utf-8")

    def test_silent_claude_is_thinking_not_waiting(self):
        self.assertEqual(self.minute(), ["  planlægning ... 1 min · tænker · intet skrevet endnu"])
        self.assertEqual(self.minute(False), ["  planlægning ... 1 min · venter · 0 tokens"])
        self.assertEqual(self.minute(True, ("skriver", "a")), ["  planlægning ... 1 min · skriver · 1 tokens"])

    def test_the_usual_time_is_the_newest_three_of_the_same_kind(self):
        mine, end = "planlægning (Claude opus)", "===== slut: 9 tokens på {} min ====="
        self.earlier(1, mine, end.format("55.0"))   # the fourth newest: too old to count
        for day, mins in ((2, "15.7"), (3, "27.6"), (4, "20.0")):
            self.earlier(day, mine, end.format(mins))
        self.earlier(5, mine, "(afbrudt efter 30.0 min: timeout)")
        self.earlier(8, mine, "===== slut: 0 tokens på 1.1 min =====")
        self.earlier(6, "review (Claude opus)", end.format("2.0"))
        self.earlier(7, "planlægning (Claude sonnet)", end.format("3.0"))
        self.assertEqual(self.minute(), ["  planlægning ... 1 min · tænker · plejer at tage 16–28 min i alt"])

    def test_one_earlier_call_gives_one_number(self):
        self.earlier(1, "planlægning (Claude opus)", "===== slut: 9 tokens på 15.7 min =====")
        self.assertEqual(self.minute(), ["  planlægning ... 1 min · tænker · plejer at tage 16 min i alt"])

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
