"""Strata som lokal worker: hvem har grafikkortet, og får workeren den rigtige model? Mod falske servere, uden Strata."""
import json, os, sys, tempfile, threading, time, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import liveproxy
import orchestrator as o
import strata_server as s
import webview

M = "strata-qwen4-35b-128k"
GLIMMER = "strata-glimmer-1.5-abliterated-128k"
INKLING = "strata-inkling-2-mini-128k"
AGENTS = "strata-agents-a1-35b-128k"
COMPACT = "strata-qwen4-35b-compact-128k"
PROFILE = """- id: llm-pi-ai
  name: "@deepseek-ai/dsh-llm-pi-ai"
  config:
    providers:
      nvidia:
        baseURL: https://example.invalid/v1
        models:
          - id: sky
      ollama:
        baseURL: http://127.0.0.1:11434/v1
        timeoutMs: 600000
        models:
          - id: qwen4-35b-64k:latest
            contextWindow: 65536
- id: agent-default-model
  config:
    provider: ollama
    model: qwen4-35b-64k:latest
- id: compaction-basic
  config:
    modelPolicies:
      - provider: ollama
        model: qwen4-35b-64k:latest
"""


class Fake:
    """Strata og Ollama på samme port: de har ingen stier til fælles."""

    def __init__(self):
        self.model = s.MODELS[M]["serves"]
        self.service, self.loaded, self.in_flight, self.last, self.ollama, self.calls = "strata", True, 0, 0, [], []
        self.live, self.answer = {}, threading.Event()   # what /metrics says; the answer waits for the event when it is cleared
        self.answer.set()
        self.timings = {"timings": {"predicted_ms": 60.0}}
        me = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def out(self, d):
                b = json.dumps(d).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                if self.path == "/v1/status":
                    return self.out({"service": me.service, "model": me.model, "loaded": me.loaded,
                                     "activity": {"in_flight": me.in_flight, "last_request_at": me.last}})
                if self.path == "/metrics":
                    return self.out({"live": me.live})
                self.out({"models": [{"name": n, "size_vram": v} for n, v in me.ollama]})

            def do_POST(self):
                d = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                me.calls.append((self.path, d))
                if self.path == "/v1/unload":
                    me.loaded = False
                elif self.path == "/v1/load":
                    me.loaded = True
                elif self.path == "/api/generate":
                    me.ollama = [x for x in me.ollama if x[0] != d["model"]]
                elif self.path == "/api/chat":
                    return self.out({"message": {"content": "ollama"}, "done": True})
                elif self.path == "/v1/chat/completions":
                    me.answer.wait(10)
                    return self.out({"choices": [{"message": {"content": '{"ok": true}'}}],
                                     "usage": {"prompt_tokens": 7, "completion_tokens": 3}, **me.timings})
                self.out({})
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def paths(self):
        return [p for p, _ in self.calls]


class Base(unittest.TestCase):
    def setUp(self):
        self.f = Fake()
        self.addCleanup(self.f.srv.server_close)
        self.addCleanup(self.f.srv.shutdown)
        port = self.f.srv.server_address[1]
        self.said = []
        for p in (mock.patch.multiple(s, PORT=port, URL=f"http://127.0.0.1:{port}", OLLAMA=f"http://127.0.0.1:{port}", FREE_S=1),
                  mock.patch.object(s, "installed", return_value=[M]),
                  mock.patch.multiple(o, OLLAMA=f"http://127.0.0.1:{port}/api/chat", say=self.said.append, WORKER="dsh",
                                      LIVE=None, LIVE_PATCH=None, STRATA_BUSY=False, CLOUD=False, CLOUD_ONLY=False, CLOUD_ACTIVE=False),
                  mock.patch.dict(os.environ, {"ORCH_DSH_MODEL": M, "ORCH_NO_LIVE": "1"})):
            p.start()
            self.addCleanup(p.stop)


class Card(Base):
    def test_start_frees_ollama_before_strata_takes_the_card(self):
        self.f.loaded, self.f.ollama = False, [("stor", 9), ("paa-cpu", 0)]
        self.assertIsNone(s.start(self.said.append, M))
        self.assertEqual(self.f.calls, [("/api/generate", {"model": "stor", "keep_alive": 0}), ("/v1/load", {})])

    def test_a_loaded_model_is_not_loaded_again(self):
        self.assertIsNone(s.start(self.said.append, M + ":latest"))
        self.assertEqual(self.f.calls, [])

    def test_a_model_ollama_does_not_let_go_of_is_reported(self):
        with mock.patch.object(s, "_ollama_on_gpu", return_value=["stor"]):
            self.assertIsNone(s.start(self.said.append, M))
        self.assertIn("slipper ikke stor", self.said[0])

    def test_release_waits_for_a_worker(self):
        self.f.in_flight = 1
        self.assertFalse(s.release())
        self.assertTrue(self.f.loaded)
        self.assertTrue(s.release(force=True))
        self.assertFalse(self.f.loaded)

    def test_another_program_on_the_port_is_not_strata(self):
        self.f.service = "noget andet"
        self.assertIsNone(s.status())
        self.assertFalse(s.release(force=True))
        self.assertEqual(self.f.calls, [])

    def test_nothing_is_downloaded_when_the_model_is_missing(self):
        self.f.service = "ingen"
        with mock.patch.object(s, "installed", return_value=[]), mock.patch.object(s.subprocess, "Popen") as run:
            self.assertIn("ikke hentet", s.start(self.said.append, M))
        run.assert_not_called()

    def test_launch_keeps_memory_free_and_lets_go_by_itself(self):
        with mock.patch.object(s, "program", return_value="strata.cmd"), mock.patch.object(s.subprocess, "Popen") as run:
            run.return_value.wait.return_value = 0
            self.assertIsNone(s._launch(M))
        cmd = " ".join(run.call_args[0][0])
        for part in ("STRATA_Q4S_PCIE_TIER=0", f"idle-unload={s.IDLE_S}", f"--port {s.PORT}", "--access local", "--context 128k"):
            self.assertIn(part, cmd)

    def test_inkling_drafts_and_agents_a1_compresses_its_memory(self):
        for model, option in ((INKLING, "--drafting dflash2"), (AGENTS, "--kv int8")):
            with mock.patch.object(s, "program", return_value="strata.cmd"), mock.patch.object(s.subprocess, "Popen") as run:
                run.return_value.wait.return_value = 0
                self.assertIsNone(s._launch(model))
            cmd = " ".join(run.call_args[0][0])
            self.assertIn(option, cmd)
            self.assertIn("--context 128k", cmd)

    def test_the_default_thinking_level_shown_is_the_one_strata_is_started_with(self):
        for model, level in ((GLIMMER, "medium"), (INKLING, "high")):
            launch = " ".join(s.MODELS[model]["launch"])
            self.assertIn(f"--set reasoning_effort={level}", launch)
            self.assertEqual(webview.think_info("strata", model)[1], level)

    def test_another_strata_model_starts_the_server_again(self):
        def launch(model, restart=False):
            self.f.model, self.f.loaded = s.MODELS[model]["serves"], True
            self.launched = (model, restart)
        for was_loaded in (True, False):
            self.f.model, self.f.loaded = s.MODELS[M]["serves"], was_loaded
            with mock.patch.object(s, "installed", return_value=[M, GLIMMER]), mock.patch.object(s, "_launch", launch):
                self.assertIsNone(s.start(self.said.append, GLIMMER))
            self.assertEqual(self.launched, (GLIMMER, True))
            self.assertEqual(s.name_of(s.status()), GLIMMER)
        self.assertNotIn("/v1/load", self.f.paths())     # it would load the old model again

    def test_a_model_another_worker_uses_is_not_thrown_out(self):
        self.f.in_flight = 1
        with mock.patch.object(s, "installed", return_value=[M, GLIMMER]), mock.patch.object(s, "_launch") as launch:
            self.assertIn(f"i brug med {M}", s.start(self.said.append, GLIMMER))
        launch.assert_not_called()

    def test_restart_is_only_asked_for_when_a_server_is_up(self):
        for restart in (True, False):
            with mock.patch.object(s, "program", return_value="strata.cmd"), mock.patch.object(s.subprocess, "Popen") as run:
                run.return_value.wait.return_value = 0
                s._launch(GLIMMER, restart)
            self.assertEqual("--restart" in run.call_args[0][0], restart)

    def test_a_failed_launch_says_why(self):
        def run(cmd, stdout=None, **k):
            stdout.write("Henter\nIkke plads på kortet\n".encode())
            return mock.Mock(wait=lambda timeout: 3)
        with mock.patch.object(s, "program", return_value="strata.cmd"), mock.patch.object(s.subprocess, "Popen", run):
            self.assertIn("Ikke plads på kortet", s._launch(M))


class Installed(unittest.TestCase):
    def test_the_plain_glimmer_is_not_listed_as_the_abliterated(self):
        c = s.MODELS[GLIMMER]
        with tempfile.TemporaryDirectory() as d, mock.patch.object(s, "_home", return_value=Path(d)), \
                mock.patch.object(s, "program", return_value="strata.cmd"):
            f, cfg = Path(d) / "Strata-data" / c["done"], Path(d) / "install" / c["config"][0]
            f.parent.mkdir(parents=True)
            cfg.parent.mkdir()
            f.write_text("x")
            self.assertEqual(s.installed(), [])
            cfg.write_text(json.dumps({"args": ["--model", "C:\\\\x\\\\Muse-Glimmer-1.5-30B-GSQ-RCO-IQ3_XXS.gguf"]}))
            self.assertEqual(s.installed(), [])
            cfg.write_text(json.dumps({"args": ["--model", str(f)]}))
            self.assertEqual(s.installed(), [GLIMMER])

    def test_inkling_is_listed_when_its_file_is_checked(self):
        c = s.MODELS[INKLING]
        with tempfile.TemporaryDirectory() as d, mock.patch.object(s, "_home", return_value=Path(d)), \
                mock.patch.object(s, "program", return_value="strata.cmd"):
            f = Path(d) / "Strata-data" / c["done"]
            f.parent.mkdir(parents=True)
            f.with_suffix("").write_text("x")          # the model itself, still being fetched or checked
            self.assertEqual(s.installed(), [])
            f.write_text("x")
            self.assertEqual(s.installed(), [INKLING])
        self.assertEqual(s.name_of({"model": c["serves"]}), INKLING)

    def test_the_two_builds_of_qwen4_are_kept_apart(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(s, "_home", return_value=Path(d)), \
                mock.patch.object(s, "program", return_value="strata.cmd"):
            for m, listed in ((M, [M]), (COMPACT, [M, COMPACT])):
                f = Path(d) / "Strata-data" / s.MODELS[m]["done"]
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text("x")
                self.assertEqual(s.installed(), listed)
        for m, build in ((M, "balanced"), (COMPACT, "compact")):
            launch = s.MODELS[m]["launch"]
            self.assertEqual(launch[launch.index("--model") + 1], build)
            self.assertEqual(s.name_of({"model": s.MODELS[m]["serves"]}), m)

    def test_a_model_file_of_our_own_is_started_from_stratas_folder(self):
        run = mock.Mock(return_value=mock.Mock(wait=lambda timeout: 0))
        with mock.patch.object(s, "_home", return_value=Path("X:/Strata")), mock.patch.object(s, "program", return_value="strata.cmd"), \
                mock.patch.object(s.subprocess, "Popen", run):
            self.assertIsNone(s._launch(AGENTS))
        cmd = run.call_args[0][0]
        path = Path(cmd[cmd.index("--model-path") + 1])
        self.assertEqual(path, Path("X:/Strata/Strata-data") / s.MODELS[AGENTS]["done"])
        self.assertNotIn("{data}", " ".join(cmd))


class Questions(Base):
    BODY = {"model": "qwen", "format": {"type": "object"}, "options": {"num_predict": 50}, "messages": [{"role": "user", "content": "?"}]}

    def test_strata_answers_while_the_worker_is_on_it(self):
        with mock.patch.object(o, "STRATA_BUSY", True):
            out = o.ollama_chat(self.BODY, 5)
        self.assertEqual((json.loads(out["message"]["content"]), out["prompt_eval_count"], out["eval_count"]), ({"ok": True}, 7, 3))
        path, d = self.f.calls[0]
        self.assertEqual((path, d["max_tokens"], d["response_format"]["json_schema"]["schema"]), ("/v1/chat/completions", 50, {"type": "object"}))
        self.assertIn("i stedet for qwen", self.said[0])

    def test_otherwise_strata_lets_go_and_the_chosen_model_answers(self):
        with mock.patch.object(o, "planner_live_on", return_value=False):
            self.assertEqual(o.ollama_chat(self.BODY, 5)["message"]["content"], "ollama")
        self.assertEqual(self.f.paths(), ["/v1/unload", "/api/chat"])

    def test_a_tip_does_not_take_the_card_between_two_calls_from_the_worker(self):
        self.f.last = time.time() - 20
        with mock.patch.object(sys, "argv", ["orchestrator.py", "tip", "x"]):
            self.assertTrue(o.strata_answers())
        self.assertFalse(o.strata_answers())


class Worker(Base):
    def overlay(self, **env):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"DSH_HOME": d, **env}):
            f = Path(d) / "profiles" / "headless" / "cordis.patch.yml"
            f.parent.mkdir(parents=True)
            f.write_text(PROFILE, encoding="utf-8")
            o.start_live(mock.Mock(logs=Path(d) / "logs", proj=Path(d)))
            if o.LIVE:
                self.addCleanup(o.LIVE.close)
            self.assertEqual(f.read_text(encoding="utf-8"), PROFILE)   # the user's own file is not changed
            return o.LIVE_PATCH.read_text(encoding="utf-8")

    def test_the_overlay_gives_dsh_the_model_without_the_live_view(self):
        text = self.overlay()
        self.assertIsNone(o.LIVE)
        self.assertIn(f"baseURL: {s.URL}/v1", text)
        self.assertNotIn("11434", text)
        self.assertLess(text.index("ollama:"), text.index(f"- id: {M}"))     # in Ollama's list, not NVIDIA's
        self.assertIn(f"            contextWindow: 131072\n            maxTokens: 32768\n          - id: qwen4-35b-64k:latest", text)
        self.assertIn(f"    provider: ollama\n    model: {M}", text)
        self.assertEqual(text.count("- id: compaction-basic"), 1)
        self.assertIn(f"        model: {M}\n        headroomTokens", text)
        self.assertIn("        model: qwen4-35b-64k:latest", text)            # the other policies are kept
        self.assertTrue(text.endswith(o.tools_off_patch()))

    def test_the_live_view_asks_strata(self):
        text = self.overlay(ORCH_NO_LIVE="")
        self.assertEqual((o.LIVE.up_port, o.LIVE.name), (s.PORT, "Strata"))
        self.assertIn(f"baseURL: {o.LIVE.url}/v1", text)

    def test_ollama_overlay_is_unchanged(self):
        self.assertNotIn("compaction-basic", liveproxy.make_patch(PROFILE, "http://127.0.0.1:1"))

    def test_context_is_the_models_own(self):
        self.assertEqual((o.dsh_model_context_k(M), o.model_context_size()), (128, 131072))

    def test_strata_that_cannot_start_is_not_a_failed_attempt(self):
        task = {"id": "M1.T1", "title": "t", "prompt": "p", "files": [], "done_when": "d", "test": "x", "attempts": 1}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(s, "start", return_value="Strata kunne ikke startes: x"), \
                mock.patch.object(o, "_drive_worker") as run:
            st = o.State(d)
            st.data = {"goal": "g", "milestones": []}
            result = o.run_worker(st, task)
        run.assert_not_called()
        self.assertRegex(result, o.INFRA_RE)
        self.assertIn("Strata kunne ikke startes: x", result)

    def test_waiting_starts_strata_again(self):
        with mock.patch.object(s, "start", side_effect=["nej", None]) as start, mock.patch.object(o.time, "sleep"), \
                mock.patch.object(o, "notify") as push:
            o.wait_for_model({"id": "M1.T1"})
        self.assertEqual(start.call_count, 2)
        self.assertIn("Strata svarer ikke", push.call_args[0][0])


class Page(Base):
    def test_strata_can_be_chosen_as_worker(self):
        with mock.patch.object(webview, "_dsh_models", return_value=(["qwen"], "qwen")), \
                mock.patch.object(webview, "_http_json", side_effect=OSError), mock.patch.object(webview, "_deepseek_ids", return_value=[]), \
                mock.patch.object(webview, "system_info", return_value={}):
            opt = webview.settings_options()
        self.assertEqual((opt["dsh"], opt["strata"], opt["dsh_default"], opt["loaded"]), ([M, "qwen"], [M], "qwen", [M]))
        self.assertEqual(opt["contexts"][M], 128)
        self.assertEqual(webview.clean_settings({"dsh_model": M}), ({"dsh_model": M}, None))

    def test_strata_can_be_a_planner_in_the_model_test(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(webview, "BENCH_DIR", Path(d)), \
                mock.patch.object(webview.subprocess, "Popen") as run:
            run.return_value.pid = 1
            self.assertEqual(webview.bench_start({"type": "planner", "kind": "local", "model": M})[0], 200)
        run.assert_called_once()


class Planner(Base):
    SCHEMA = {"type": "object"}

    def ask(self, model, **body):
        with mock.patch.object(o, "planner_live_on", return_value=False):
            return o.ollama_chat({"model": model, "format": self.SCHEMA, "messages": [], **body}, 5)

    def test_a_strata_planner_is_asked_on_strata_with_the_models_own_limit(self):
        self.ask(M)
        path, d = self.f.calls[0]
        self.assertEqual((path, d["max_tokens"]), ("/v1/chat/completions", s.MODELS[M]["max_tokens"]))
        self.assertEqual(d["response_format"]["json_schema"]["schema"], self.SCHEMA)

    def test_compact_has_more_room_for_a_plan_but_not_as_worker(self):
        compact = "strata-qwen4-35b-compact-128k"
        with mock.patch.object(s, "start", return_value=None), mock.patch.object(s, "loaded", return_value=""), \
                mock.patch.object(s, "ask", return_value={}) as ask:
            self.ask(compact)
        self.assertEqual(ask.call_args[0][2], 49152)
        self.assertEqual(s.MODELS[compact]["max_tokens"], 32768)    # dsh reads this one for a worker
        self.assertEqual({m for m in s.MODELS if s.plan_tokens(m) != s.MODELS[m]["max_tokens"]}, {compact})

    def test_the_limit_is_that_of_the_model_that_answers(self):
        with mock.patch.object(o, "STRATA_BUSY", True):      # a worker has loaded M, so M answers for Compact
            self.ask("strata-qwen4-35b-compact-128k")
        self.assertEqual(self.f.calls[0][1]["max_tokens"], s.MODELS[M]["max_tokens"])

    def test_the_planners_model_is_started_first(self):
        with mock.patch.object(s, "start", return_value=None) as start, mock.patch.object(s, "ask", return_value={}):
            self.ask(GLIMMER)
        self.assertEqual(start.call_args[0][1], GLIMMER)

    def test_a_working_worker_keeps_its_model(self):
        with mock.patch.object(o, "STRATA_BUSY", True), mock.patch.object(s, "start") as start:
            self.ask(GLIMMER)
        start.assert_not_called()
        self.assertEqual(self.f.calls[0][0], "/v1/chat/completions")
        self.assertIn(f"i stedet for {GLIMMER}", self.said[0])

    def live_file(self, other=False, **live):
        """The live file of one planner call, read while the model works and when it is done."""
        self.f.live = {"running": 1, **live}
        self.f.answer.clear()
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        read = lambda: "".join(f.read_text(encoding="utf-8") for f in Path(d.name).glob("*.live.txt"))
        with mock.patch.multiple(o, PLANNER_LIVE_DIR=Path(d.name), PLANNER_LABEL="planlægger", STRATA_LOOK_S=0.01), \
                mock.patch.dict(os.environ):
            os.environ.pop("ORCH_NO_LIVE", None)
            t = threading.Thread(target=lambda: o.ollama_chat({"model": M, "format": self.SCHEMA, "messages": []}, 5))
            t.start()
            end = time.time() + (0.3 if other else 5)
            while time.time() < end and "tokens" not in read():
                time.sleep(0.01)
            meanwhile = read()
            self.f.answer.set()
            t.join(10)
        return meanwhile, read()

    def test_the_live_file_shows_how_far_strata_is(self):
        meanwhile, after = self.live_file(phase="thinking", generated=6639, tok_s_mean=71.4)
        self.assertIn("--- tænker ---\ntænker · 6.639 tokens · 71 tok/s", meanwhile)
        self.assertIn('--- skriver ---\n{"ok": true}', after)
        self.assertIn("===== slut: 3 tokens på", after)   # the number Strata gives with the answer
        self.assertIn("skriver svaret · 9 tokens", self.live_file(phase="answering", generated=9)[0])

    def test_numbers_that_may_be_another_answers_are_not_shown(self):
        for other in ({"running": 2}, {"queued": 1}, {"phase": "reading the prompt"}):
            meanwhile, after = self.live_file(other=True, **{"phase": "thinking", "generated": 6639, **other})
            self.assertNotIn("6.639", meanwhile + after)
            self.assertIn('{"ok": true}', after)

    def test_the_model_test_gets_the_speed(self):
        import bench
        with mock.patch.object(o, "planner_live_on", return_value=False), mock.patch.object(bench, "o", o):
            self.assertEqual(bench.call_planner("local", M, "s", "u")[1]["tps"], 50.0)   # 3 tokens in 60 ms
            self.f.timings = {}   # a Strata that does not say: no speed, and not a wrong one
            self.assertIsNone(bench.call_planner("local", M, "s", "u")[1]["tps"])

    def test_a_planner_that_cannot_start_says_why(self):
        self.f.loaded = False
        with mock.patch.object(s, "start", return_value="x mangler"), self.assertRaisesRegex(RuntimeError, "x mangler"):
            self.ask(M)


if __name__ == "__main__":
    unittest.main()
