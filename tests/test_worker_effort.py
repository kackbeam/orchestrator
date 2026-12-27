"""How much the worker thinks: local models, cloud models and Claude all get the level the user chose. No real model is asked."""
import contextlib, io, json, os, sys, tempfile, threading, unittest, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import liveproxy
import orch_common as common
import orchestrator as o
import webview
from tests.test_cloud_worker_provider import PATCH

QWEN = {"off": False, "low": "low", "high": "high", "max": "xhigh"}
TOOLS = [{"type": "function", "function": {"name": "pwsh"}}]


@contextlib.contextmanager
def model_server(refuses=()):
    """A model server that refuses requests with these fields. Yields (url, bodies)."""
    seen = []

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def do_POST(self):
            b = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append(b)
            bad = any(k in b for k in refuses)
            out = b'{"error": "nej"}' if bad else b'data: {"choices": [{"delta": {"content": "ok"}}]}\n\n'
            self.send_response(400 if bad else 200)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{s.server_address[1]}", seen
    finally:
        s.shutdown()
        s.server_close()


class Proxy(unittest.TestCase):
    def ask(self, proxy, **body):
        body = {"model": "m", "stream": True, "messages": [{"role": "user", "content": "æøå"}], **body}
        req = urllib.request.Request(proxy.url + "/v1/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"})
        try:
            return urllib.request.urlopen(req, timeout=10).read().decode()
        except urllib.error.HTTPError as e:
            return e.code

    def proxy(self, url, extra):
        p = liveproxy.LiveProxy(url, "Ollama")
        self.addCleanup(p.close)
        p.extra = extra
        return p

    def test_the_level_is_put_in_the_workers_own_calls_only(self):
        with model_server() as (url, seen):
            p = self.proxy(url, {"reasoning_effort": "low"})
            self.assertIn("ok", self.ask(p, tools=TOOLS))
            self.ask(p)                       # dsh's side call: a title, without tools
            p.inject = lambda: " tip"
            self.ask(p, tools=TOOLS)
        self.assertEqual([b.get("reasoning_effort") for b in seen], ["low", None, "low"])
        self.assertEqual([b["messages"][0]["content"] for b in seen], ["æøå", "æøå", "æøå tip"])

    def test_without_a_level_the_request_is_not_touched(self):
        with model_server() as (url, seen):
            self.ask(self.proxy(url, None), tools=TOOLS)
        self.assertEqual(set(seen[0]), {"model", "stream", "messages", "tools"})

    def test_a_refused_level_is_dropped_for_the_rest_of_the_run(self):
        with model_server(refuses=["reasoning_effort"]) as (url, seen):
            p = self.proxy(url, {"reasoning_effort": "max"})
            self.assertIn("ok", self.ask(p, tools=TOOLS))
            self.assertIn("ok", self.ask(p, tools=TOOLS))
            events = p.pop_events()
        self.assertEqual(["reasoning_effort" in b for b in seen], [True, False, False])
        self.assertEqual(len(events), 1)
        self.assertIn("afviste tænkeniveauet", events[0])

    def test_another_error_is_passed_on_and_the_level_kept(self):
        with model_server(refuses=["model"]) as (url, seen):
            p = self.proxy(url, {"reasoning_effort": "low"})
            self.assertEqual(self.ask(p, tools=TOOLS), 400)
        self.assertEqual((p.extra, p.pop_events()), ({"reasoning_effort": "low"}, []))


class Level(unittest.TestCase):
    def test_turning_down_does_not_hit_the_hard_tasks(self):
        for chosen, own, handed_on in (("off", "off", ""), ("low", "low", ""), ("medium", "medium", ""), ("high", "high", "high"),
                                       ("max", "max", "max"), ("", "", ""), ("nonsense", "", "")):
            with mock.patch.object(o, "WORKER_EFFORT", chosen):
                self.assertEqual((o.worker_effort(), o.worker_effort(True)), (own, handed_on), chosen)

    def test_local_words(self):
        for chosen, ollama, strata in (("off", "none", "none"), ("max", "xhigh", "xhigh"), ("medium", "high", "high")):
            with mock.patch.multiple(o, WORKER_EFFORT=chosen, WORKER="dsh", say=mock.DEFAULT, ollama_levels=lambda m: QWEN):
                for model, sent in (("qwen4-35b-64k", ollama), ("strata-qwen4-35b-128k", strata)):
                    with mock.patch.dict(os.environ, {"ORCH_DSH_MODEL": model}):
                        self.assertEqual(o.local_level(), sent, (chosen, model))
        self.assertEqual(common.openai_think(True), "high")

    def test_old_settings_still_count(self):
        self.assertEqual(common.migrate_settings({"cloud_effort": "max", "cloud": "only"}), {"worker_effort": "max", "cloud": "only"})
        self.assertEqual(common.migrate_settings({"cloud_effort": "max", "worker_effort": "low"}), {"worker_effort": "low"})
        self.assertEqual(common.migrate_settings(None), {})

    def test_a_project_that_used_hermes_goes_on_with_dsh(self):
        old = {"worker": "hermes", "hermes_model": "qwen4-35b-256k:latest", "cloud": "off"}
        self.assertEqual(common.migrate_settings(old), {"worker": "dsh", "cloud": "off"})
        self.assertEqual(old["worker"], "hermes")   # the caller's own settings are not changed
        self.assertEqual(o.SETTINGS_ENV["worker_effort"], "ORCH_WORKER_EFFORT")
        self.assertEqual(webview.clean_settings({"worker_effort": "medium", "cloud_effort": "max"}), ({"worker_effort": "medium"}, None))


class Start(unittest.TestCase):
    """What start_live, start_cloud and the Claude worker do with the level."""
    def run_in_folder(self, fn, **patch):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"DSH_HOME": d, "ORCH_NO_LIVE": "", **patch.pop("env", {})}), \
                mock.patch.multiple(o, **{"WORKER": "dsh", "LIVE": None, "LIVE_PATCH": None, "LIVE_CLOUD": None, "CLOUD": False,
                                          "CLOUD_PATCH": None, "CLOUD_LABEL": "", "CLOUD_PROVIDER": "", "start_reviews": mock.Mock(),
                                          "say": mock.Mock(), "ollama_levels": lambda m: QWEN, **patch}):
            f = Path(d) / "profiles" / "headless" / "cordis.patch.yml"
            f.parent.mkdir(parents=True)
            f.write_text(PATCH, encoding="utf-8")
            fn(mock.Mock(logs=Path(d) / "logs", proj=Path(d)))
            for p in (o.LIVE, o.LIVE_CLOUD):
                if p:
                    self.addCleanup(p.close)
            text = o.CLOUD_PATCH.read_text(encoding="utf-8") if o.CLOUD_PATCH else ""
            return o.LIVE, o.LIVE_CLOUD, text, " ".join(str(c.args[0]) for c in o.say.call_args_list)

    def cloud(self, provider, model, level, only=True):
        cfg = {"label": provider, "provider": provider, "key": "k", "key_env": "K", "base_url": "http://127.0.0.1:1/v1",
               "is_deepseek": provider == "deepseek", "cloud_model": model, "max_tokens": 1000, "worker_max_tokens": 1000}
        return self.run_in_folder(lambda st: o.start_cloud(st, True), CLOUD_MODEL=model, CLOUD_ONLY=only, WORKER_EFFORT=level,
                                  cloud_config=lambda *a: cfg)[1:]

    def test_local_worker(self):
        for level, extra in (("low", {"reasoning_effort": "low"}), ("off", {"reasoning_effort": "none"}), ("", None)):
            live, *_ = self.run_in_folder(o.start_live, WORKER_EFFORT=level, CLOUD_ONLY=False, env={"ORCH_DSH_MODEL": "qwen4-35b-64k"})
            self.assertEqual(live.extra, extra)

    def test_deepseek_gets_it_from_dsh_as_before(self):
        for level, line in (("", "reasoningEffort: high"), ("max", "reasoningEffort: max"), ("medium", "reasoningEffort: high"), ("off", None)):
            proxy, text, _ = self.cloud("deepseek", "deepseek-flash", level)
            self.assertEqual(proxy.extra, {"reasoning_effort": "none"} if level == "off" else None)   # dsh cannot say "off"
            self.assertIn(line, text) if line else self.assertNotIn("reasoningEffort", text)
            self.assertTrue(text.endswith(o.tools_off_patch()))

    def test_nvidia_and_gemini_get_it_from_the_proxy(self):
        for provider, model, level, extra in (
                ("nvidia", "nvidia/nemotron-3.5-super-vl-120b-a12b", "low", {"reasoning_effort": "low"}),
                ("nvidia", "qwen/qwen4-35b-a3b", "off", {"chat_template_kwargs": {"enable_thinking": False}}),
                ("gemini", "gemini-3.8-flash", "max", {"reasoning_effort": "high"}),
                ("gemini", "gemini-3.8-flash", "", None), ("nvidia", "moonshotai/kimi-k3.1-pro", "max", None)):
            proxy, text, log = self.cloud(provider, model, level)
            self.assertEqual(proxy.extra, extra, (model, level))
            self.assertNotIn("reasoningEffort", text)
        self.assertIn("modellens standard", log)

    def test_a_low_local_level_does_not_follow_a_task_to_the_cloud(self):
        self.assertIn("reasoningEffort: high", self.cloud("deepseek", "deepseek-flash", "off", only=False)[1])
        self.assertIsNone(self.cloud("gemini", "gemini-3.8-flash", "low", only=False)[0].extra)

    def claude(self, worker, level):
        class Stop(Exception):
            pass
        with mock.patch.multiple(o, WORKER=worker, WORKER_EFFORT=level, say=mock.DEFAULT, craft_on=lambda: False, tries=lambda t: 3), \
                mock.patch.object(o.shutil, "which", return_value="claude"), mock.patch.object(o.subprocess, "Popen", side_effect=Stop) as popen, \
                tempfile.TemporaryDirectory() as d, contextlib.suppress(Stop):
            o.run_claude_worker(mock.Mock(proj=Path(d)), {"id": "M1.T1", "attempts": 1}, "p", lambda s: Path(d) / f"x{s}")
        cmd = popen.call_args.args[0]
        return cmd[cmd.index("--effort") + 1] if "--effort" in cmd else None

    def test_claude(self):
        self.assertEqual([self.claude("claude", x) for x in ("low", "max", "off", "")], ["low", "max", "low", None])
        self.assertEqual([self.claude("dsh", x) for x in ("low", "max")], [None, "max"])   # taking over after failures


class Page(unittest.TestCase):
    def test_worker_models_have_the_badge(self):
        with mock.patch.object(webview.strata_server, "installed", return_value=["strata-qwen4-35b-128k"]):
            t = webview.think_options([], [])
        self.assertEqual(t["strata-qwen4-35b-128k"], {"levels": ["off", "low", "high", "max"], "std": "high"})
        for m in webview.strata_server.MODELS:
            self.assertTrue(common.think_levels("strata", m), m)
        src = Path(webview.__file__).read_text(encoding="utf-8")
        keys = src[src.index("const THINK_KEYS"):].split("\n")[0]
        for k in ("dsh_model", "cloud_model", "local_model"):
            self.assertIn(f'"{k}"', keys)
        self.assertNotIn("test_review", keys)


if __name__ == "__main__":
    unittest.main()
