"""Neutrino på sin egen server: samme regler for grafikkortet som Strata. Mod en falsk server, uden Fermions program."""
import json, os, subprocess, sys, tempfile, threading, time, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import neutrino_server as n
import orch_common as common
import orchestrator as o
import strata_server as s

M = s.NEUTRINO
STRATA = "strata-qwen4-35b-compact-128k"


class Fake:
    """Fermions server. Den er kun vores, når STATE siger dens pid."""

    def __init__(self):
        self.model, self.pid, self.queue, self.asked = "neutrino-2", 4242, {"running": 0, "waiting": 0, "served": 0}, []
        me = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def out(self, d):
                b = b"  " + json.dumps(d).encode()     # it may send spaces first, while a question waits for its turn
                self.send_response(200)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                self.out({"status": "ok", "model": me.model, "pid": me.pid, "queue": me.queue})

            def do_POST(self):
                me.asked.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.out({"choices": [{"message": {"content": '{"ok": true}'}}], "usage": {"prompt_tokens": 7, "completion_tokens": 50},
                          "fermion_stats": {"decode_tok_s": 100.0}})
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, args=(0.02,), daemon=True).start()


class Base(unittest.TestCase):
    def setUp(self):
        self.f = Fake()
        self.addCleanup(self.f.srv.server_close)
        self.addCleanup(self.f.srv.shutdown)
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir, self.said, self.killed = Path(d.name), [], []
        for p in (mock.patch.object(n, "PORT", self.f.srv.server_address[1]),
                  mock.patch.object(n, "_kill", self.killed.append),
                  mock.patch.dict(os.environ, {"ORCH_NEUTRINO_DIR": d.name}),
                  mock.patch.object(s, "_strata_status", lambda: self.strata),
                  mock.patch.object(s, "free_ollama", lambda say: None)):
            p.start()
            self.addCleanup(p.stop)
        self.strata = None

    def ours(self, last=0):
        n._write_state({"server_pid": self.f.pid, "last": last})

    def install(self):
        for f in (n._program(), self.dir / "models/neutrino-2-server.weights", self.dir / "models/neutrino-2-draft-server.weights"):
            self.assertFalse(n.installed())
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("x")


class Server(Base):
    def test_listed_only_when_program_and_both_files_are_there(self):
        with mock.patch.object(s, "program", return_value=""):
            self.assertEqual(s.installed(), [])
            self.install()
            self.assertEqual(s.installed(), [M])

    def test_a_server_the_user_started_is_neither_used_nor_stopped(self):
        self.install()
        self.assertIsNone(s.status())                                   # no state file
        n._write_state({"server_pid": 1, "last": 0})                    # an old one, from a server that is gone
        self.assertIsNone(s.status())
        self.assertFalse(s.release(force=True))
        with mock.patch.object(n.subprocess, "Popen") as run:
            self.assertIn("er optaget af et andet program", s.start(self.said.append, M))
        run.assert_not_called()
        self.assertEqual(self.killed, [])

    def test_another_model_on_the_port_is_not_ours(self):
        self.ours()
        self.f.model = "noget andet"
        self.assertIsNone(n.status())

    def test_nothing_is_started_when_it_is_missing(self):
        with mock.patch.object(n.subprocess, "Popen") as run:
            self.assertIn("ikke hentet", s.start(self.said.append, M))
        run.assert_not_called()

    def test_a_running_server_is_used_as_it_is(self):
        self.ours()
        with mock.patch.object(n.subprocess, "Popen") as run:
            self.assertIsNone(s.start(self.said.append, M + ":latest"))
        run.assert_not_called()

    def test_a_failed_start_says_why(self):
        self.install()
        self.f.srv.shutdown()
        self.f.srv.server_close()
        def run(*a, **k):
            n._log_file().write_text("Starter\nIkke plads på kortet\n", encoding="utf-8")
            return mock.Mock(poll=lambda: 1)
        with mock.patch.object(n.subprocess, "Popen", run):
            self.assertIn("Ikke plads på kortet", n.start())


class Card(Base):
    def test_release_waits_for_a_worker_and_stops_only_our_server(self):
        self.ours()
        self.f.queue["running"] = 1
        self.assertTrue(s.in_use())
        self.assertFalse(s.release())
        self.assertEqual(self.killed, [])
        self.assertTrue(s.release(force=True))
        self.assertEqual(self.killed, [4242])

    def test_strata_lets_go_before_neutrino_starts(self):
        self.strata = {"service": "strata", "model": s.MODELS[STRATA]["serves"], "loaded": True, "activity": {}}
        def post(url, *a, **k):
            self.assertTrue(url.endswith("/v1/unload"))
            self.strata["loaded"] = False
        def start():
            self.assertFalse(self.strata["loaded"])
        with mock.patch.object(s, "_post", post), mock.patch.object(n, "start", start):
            self.assertIsNone(s.start(self.said.append, M))

    def test_neutrino_lets_go_before_strata_loads(self):
        self.ours()
        self.strata = {"service": "strata", "model": s.MODELS[STRATA]["serves"], "loaded": False, "activity": {}}
        self.assertEqual(s.name_of(s.status()), M)      # the one with a model on the card
        def stop():
            n._state_file().unlink()
            return True
        def post(url, *a, **k):
            self.assertIsNone(n.status())
            self.assertTrue(url.endswith("/v1/load"))
            self.strata["loaded"] = True
        with mock.patch.object(n, "stop", stop), mock.patch.object(s, "_post", post):
            self.assertIsNone(s.start(self.said.append, STRATA))
        self.assertTrue(self.strata["loaded"])

    def test_neither_throws_the_other_out_while_it_works(self):
        self.ours()
        self.f.queue["waiting"] = 1
        self.assertIn(f"Neutrino er i brug med {M}", s.start(self.said.append, STRATA))
        self.f.queue["waiting"] = 0
        n._state_file().unlink()
        self.strata = {"service": "strata", "model": s.MODELS[STRATA]["serves"], "loaded": True, "activity": {"in_flight": 1}}
        self.assertIn(f"Strata er i brug med {STRATA}", s.start(self.said.append, M))

    def test_a_tip_sees_the_workers_last_call(self):
        self.ours(last=time.time() - 20)
        self.assertTrue(s.in_use(120))
        self.assertFalse(s.in_use())


class Orchestrator(Base):
    def test_a_question_goes_to_neutrino_and_gets_a_speed(self):
        self.ours()
        with mock.patch.multiple(o, say=self.said.append, planner_live_on=lambda: False):
            out = o.ollama_chat({"model": M, "format": {"type": "object"}, "messages": []}, 5)
        self.assertEqual((out["message"]["content"], out["eval_count"], out["eval_duration"]), ('{"ok": true}', 50, 500_000_000))
        self.assertEqual(self.f.asked[0]["max_tokens"], 32768)
        self.assertIsNone(s.progress())

    def test_worker_overlay_live_view_context_and_name(self):
        profile = "- id: llm-pi-ai\n  config:\n    providers:\n      ollama:\n        baseURL: http://127.0.0.1:11434/v1\n" \
                  "        models:\n          - id: q:latest\n            contextWindow: 65536\n"
        f = self.dir / "profiles" / "headless" / "cordis.patch.yml"
        f.parent.mkdir(parents=True)
        f.write_text(profile, encoding="utf-8")
        with mock.patch.dict(os.environ, {"ORCH_DSH_MODEL": M, "ORCH_NO_LIVE": "", "DSH_HOME": str(self.dir)}), \
                mock.patch.multiple(o, say=self.said.append, WORKER="dsh", LIVE=None, LIVE_PATCH=None, CLOUD=False, CLOUD_ONLY=False, CLOUD_ACTIVE=False):
            o.start_live(mock.Mock(logs=self.dir / "logs", proj=self.dir))
            self.addCleanup(o.LIVE.close)
            self.assertEqual((o.LIVE.up_port, o.LIVE.name), (n.PORT, "Neutrino"))
            text = o.LIVE_PATCH.read_text(encoding="utf-8")
            self.assertEqual(o.model_context_size(), 131072)
        self.assertIn(f"          - id: {M}\n", text)
        self.assertIn("maxTokens: 32768", text)

    def test_a_server_that_cannot_be_reached_is_not_a_failed_attempt(self):
        self.assertRegex("Neutrino ikke tilgængelig", o.INFRA_RE)

    def test_the_thinking_level_shown_is_the_one_it_starts_with(self):
        self.assertEqual(common.think_info("strata", M)[1], "high")

    def test_it_never_takes_over_before_strata(self):
        self.assertEqual(list(s.MODELS)[-1], M)


class Guard(Base):
    """Vagten med et rigtigt program i stedet for Fermions."""

    def run_guard(self, seconds=0, before=None):
        p = subprocess.Popen([sys.executable, "-c", f"import time; time.sleep({seconds or 60})"])
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        with mock.patch.multiple(n, LOOK_S=0.05, IDLE_S=0.5):
            t = threading.Thread(target=n._watch, args=(p,), daemon=True)
            t.start()
            end = time.time() + 5
            while not n.status() and time.time() < end:
                time.sleep(0.01)
            self.assertTrue(n.status())
            if before:
                before()
                time.sleep(1)
                alive = t.is_alive()
            t.join(10)
            self.assertFalse(t.is_alive())
        return alive if before else None

    def test_an_unused_server_is_given_up(self):
        t0 = time.time()
        self.run_guard()
        self.assertLess(time.time() - t0, 5)

    def test_not_while_it_answers(self):
        threading.Timer(1.6, lambda: self.f.queue.update(running=0)).start()
        self.assertTrue(self.run_guard(before=lambda: self.f.queue.update(running=1)))

    def test_not_while_a_worker_runs_a_long_test(self):
        with mock.patch.object(n, "AWAKE_S", 0.05):
            let_sleep = s.keep_awake(M)
            threading.Timer(1.6, let_sleep).start()
            self.assertTrue(self.run_guard(before=lambda: None))
        s.keep_awake(STRATA)()

    def test_the_guard_ends_with_the_server(self):
        with mock.patch.object(n, "IDLE_S", 60):
            self.run_guard(seconds=1)

    def test_only_one_guard_at_a_time(self):
        self.assertFalse(n._guarded())
        with n._lock():
            self.assertTrue(n._guarded())
            with mock.patch.object(n.subprocess, "Popen") as run:
                n.guard()
            run.assert_not_called()
        self.assertFalse(n._guarded())


if __name__ == "__main__":
    unittest.main()
