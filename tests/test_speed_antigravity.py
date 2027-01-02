"""Antigravity's models in the speed test (speed_test.agy_chat), without calling agy: a small Python stub prints the
stream-json events agy prints.

Run: python -m unittest tests.test_speed_antigravity
"""
import json, subprocess, sys, tempfile, textwrap, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import orch_common  # noqa: E402
import speed_test  # noqa: E402
import webview  # noqa: E402

STUB = textwrap.dedent("""
    import json, sys, time
    def out(e): print(json.dumps(e), flush=True)
    out({"event": "init", "init": {"model": sys.argv[sys.argv.index("--model") + 1]}})
    for i in range(4):
        out({"event": "step_update", "step_update": {"step_type": "agent_response", "state": "ACTIVE", "text_delta": "vand " * 20}})
        time.sleep(0.15)
    out({"event": "result", "result": {"status": "SUCCESS", "usage": {"output_tokens": 1300, "thinking_tokens": 100}}})
""")
STUB_FAIL = 'import json; print(json.dumps({"event": "error", "error": {"message": "quota exhausted"}}), flush=True)\n'


class AgySpeed(unittest.TestCase):
    def stub(self, script):
        tmp = Path(tempfile.mkdtemp())
        f = tmp / "agy_stub.py"
        f.write_text(script, encoding="utf-8")
        return mock.patch.multiple(speed_test, agy_exe=lambda: [sys.executable, str(f)], AGY_DIR=tmp / "work")

    def test_written_tokens_over_the_time_from_first_to_last_piece(self):
        with self.stub(STUB):
            r = speed_test.agy_chat("Gemini Neon (Medium)")
        self.assertEqual(r["tokens"], 1200)            # output minus thinking
        self.assertTrue(0.3 < r["gen_s"] < 3, r)
        self.assertAlmostEqual(r["tps"], 1200 / r["gen_s"], delta=1200 / r["gen_s"] * 0.05)   # gen_s is rounded
        self.assertTrue(r["reasoning"])

    def test_an_error_from_agy_fails_the_run(self):
        with self.stub(STUB_FAIL), self.assertRaisesRegex(RuntimeError, "quota exhausted"):
            speed_test.agy_chat("Gemini Neon (Medium)")

    def test_no_agy_installed(self):
        with mock.patch.object(speed_test, "agy_exe", lambda: None), self.assertRaisesRegex(RuntimeError, "agy findes ikke"):
            speed_test.agy_chat("Gemini Helium (Medium)")

    def test_every_antigravity_model_is_a_target(self):
        slugs = [x[1] for x in speed_test.targets([s for s, _ in orch_common.AGY_SPEED])]
        self.assertEqual(slugs, [s for s, _ in orch_common.AGY_SPEED])
        self.assertIn("agy-gemini-helium", slugs)       # the default keeps its old id
        self.assertIn("agy-gemini-neon-medium", slugs)

    def test_the_page_may_start_them(self):
        bench = Path(tempfile.mkdtemp())   # both, or the real bench\speed.log is emptied
        with mock.patch.object(webview.subprocess, "Popen") as p, \
             mock.patch.object(webview, "BENCH_DIR", bench), \
             mock.patch.object(webview, "SPEED_LOG", bench / "speed.log"):
            p.return_value.pid = 1
            code, _ = webview.speed_start({"models": ["agy-gemini-neon-medium"], "runs": 1})
        self.assertEqual(code, 200)
        self.assertIn("agy-gemini-neon-medium", p.call_args[0][0])

    def test_the_ids_match_the_pickers_javascript(self):
        """The worker picker finds a model's speed by the same id: agySlug() in the page must give what agy_slug() gives."""
        src = (ROOT / "webview.py").read_text(encoding="utf-8")
        start = src.index("const agySlug = m =>")
        js = src[start:src.index("\n", src.index(";", start))]
        names = [n for n, _ in orch_common.AGY_MODELS]
        prog = (f"const o = {{agy_default: {json.dumps(orch_common.AGY_DEFAULT_MODEL)}}};\n{js}\n"
                f"console.log(JSON.stringify({json.dumps(names)}.map(agySlug)));")
        out = subprocess.run(["node", "-e", prog], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout), [orch_common.agy_slug(n) for n in names])


if __name__ == "__main__":
    unittest.main()
