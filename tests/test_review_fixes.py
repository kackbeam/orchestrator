"""Fixes from the 1.5 code review: atomic plan, test timeouts, live text, page polling."""
import gzip, http.client, json, os, sys, tempfile, threading, time, unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import liveproxy
import orchestrator as orch
import webview


class PlanFile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name) / ".orch"
        (self.dir / "logs").mkdir(parents=True)

    def test_a_reader_never_sees_half_a_plan(self):
        st = orch.State(self.tmp.name)
        st.data = {"goal": "x" * 200_000, "milestones": []}
        st.save()
        bad, stop = [], threading.Event()

        def read():
            while not stop.is_set():
                try:
                    json.loads((self.dir / "plan.json").read_text(encoding="utf-8"))
                except ValueError as e:
                    bad.append(e)
                except OSError:
                    pass
        t = threading.Thread(target=read)
        t.start()
        for i in range(60):
            st.data["n"] = i
            st.save()
        stop.set()
        t.join()
        self.assertEqual(bad, [])
        self.assertEqual(json.loads(st.file.read_text(encoding="utf-8"))["n"], 59)

    def test_page_sees_a_changed_plan_and_survives_a_broken_one(self):
        f = self.dir / "plan.json"
        f.write_text('{"goal": "a"}', encoding="utf-8")
        self.assertEqual(webview.read_plan(self.dir)["goal"], "a")
        f.write_text('{"goal": "bcd"}', encoding="utf-8")
        self.assertEqual(webview.read_plan(self.dir)["goal"], "bcd")
        f.write_text('{"goal": ', encoding="utf-8")
        self.assertEqual(webview.read_plan(self.dir)["goal"], "bcd")

    def test_stop_reason_is_found_at_the_end_of_a_big_log(self):
        log = self.dir / "logs" / "orchestrator.log"
        log.write_text("[00:00:00] linje æøå\n" * 40_000 + "[00:01:00] ⏸ Pause (PAUSE-filen fundet og fjernet).\n", encoding="utf-8")
        self.assertIn("Pause", webview.stop_reason_of(self.dir))

    def test_newest_live_file(self):
        logs = self.dir / "logs"
        for i in range(12):
            f = logs / f"M1.T{i}-1.live.txt"
            f.write_text("x", encoding="utf-8")
            os.utime(f, (1000 + (i * 7) % 12, 1000 + (i * 7) % 12))
        self.assertEqual(webview.newest_live(logs).name, "M1.T5-1.live.txt")   # 5 * 7 % 12 = 11, the highest
        self.assertIsNone(webview.newest_live(logs / "findes-ikke"))


class Capped(unittest.TestCase):
    def test_timeout_stops_the_child_processes_too(self):
        code = ("import subprocess, sys, time\nprint('før', flush=True)\n"
                "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(40)'])\ntime.sleep(40)")
        t0 = time.time()
        rc, out, _ = orch.run_capped([sys.executable, "-c", code], 2, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.assertIsNone(rc)
        self.assertIn("før", out)
        self.assertLess(time.time() - t0, 20)

    def test_a_server_left_running_does_not_hold_up_the_test(self):
        code = ("import subprocess, sys\nsubprocess.Popen([sys.executable, '-c', 'import time; time.sleep(8)'])\n"
                "print('ok'); sys.exit(3)")
        t0 = time.time()
        rc, out, _ = orch.run_capped([sys.executable, "-c", code], 30)
        self.assertEqual((rc, out.strip()), (3, "ok"))
        self.assertLess(time.time() - t0, 6)

    def test_text_on_stdin(self):
        code = "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"
        self.assertEqual(orch.run_capped([sys.executable, "-c", code], 20, stdin_text="æøå")[:2], (0, "æøå"))


class LiveText(unittest.TestCase):
    def test_a_letter_split_between_two_chunks(self):
        p = liveproxy.LiveProxy()
        self.addCleanup(p.close)
        got = []
        p._piece = lambda kind, text, me=None: got.append(text) if text else None
        raw = 'data: {"choices":[{"delta":{"content":"blåbær"}}]}\n\n'.encode()
        cut = raw.index("å".encode()) + 1
        p._parse_sse(p._parse_sse(b"", raw[:cut]), raw[cut:])
        self.assertEqual("".join(got), "blåbær")


class Notify(unittest.TestCase):
    def test_every_push_has_a_number_as_priority(self):
        """ntfy refuses a message whose priority is a word."""
        got = []
        with mock.patch.object(orch, "notify", lambda msg, priority=4, *a, **k: got.append(priority)), \
             mock.patch.object(orch, "model_up", side_effect=[False, True]), mock.patch.object(orch, "say"):
            orch.wait_for_model({"id": "M1.T1"})
        self.assertEqual(got, [4])


class Polling(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name) / ".orch"
        (d / "logs").mkdir(parents=True)
        self.plan = {"goal": "mål " * 900, "milestones": [{"title": "M1", "status": "done", "tasks": []}]}
        self.dir = d
        self.write()
        for name, val in (("start_queue_thread", lambda: None), ("pick_orch", lambda h: d)):
            p = mock.patch.object(webview, name, val)
            p.start()
            self.addCleanup(p.stop)
        h = type("H", (webview.Handler,), {"orch": d, "orch_default": d, "key": "k-test"})
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), h)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def write(self):
        (self.dir / "plan.json").write_text(json.dumps(self.plan), encoding="utf-8")

    def get(self, path, **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        c.request("GET", path, headers={"Cookie": "orchk=k-test", **headers})
        r = c.getresponse()
        return r, r.read()

    def test_the_plan_is_sent_only_when_it_changed(self):
        s = json.loads(self.get("/api/state")[1])
        self.assertEqual(len(s["milestones"]), 1)
        again = json.loads(self.get("/api/state?plan=" + s["plan_sig"])[1])
        self.assertNotIn("milestones", again)
        self.assertNotIn("goal", again)
        self.plan["milestones"].append({"title": "M2", "status": "approved", "tasks": []})
        self.write()
        self.assertEqual(len(json.loads(self.get("/api/state?plan=" + s["plan_sig"])[1])["milestones"]), 2)

    def test_big_answers_are_packed_for_a_browser_that_can_unpack(self):
        plain, body = self.get("/api/state")
        self.assertIsNone(plain.getheader("Content-Encoding"))
        r, packed = self.get("/api/state", **{"Accept-Encoding": "gzip, br"})
        self.assertEqual(r.getheader("Content-Encoding"), "gzip")
        self.assertEqual(json.loads(gzip.decompress(packed))["goal"], json.loads(body)["goal"])
        self.assertLess(len(packed), len(body))


if __name__ == "__main__":
    unittest.main()
