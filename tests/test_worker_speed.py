"""The worker's tok/s in the header: measured if there is a measurement, else from the speed test."""
import json, re, shutil, subprocess, sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import webview

RES = [{"model": "gemini-3.5-flash-lite", "now": {"time": "2026-12-23 02:20:01", "tps": 224.3}},
       {"model": "qwen4-35b-128k:latest", "now": {"time": "2026-12-22 10:00:00", "tps": 41}},
       {"model": "nede", "now": {"time": "2026-12-22 10:00:00", "tps": None, "error": "Nede"}}]


@unittest.skipUnless(shutil.which("node"), "node mangler")
class WorkerSpeed(unittest.TestCase):
    def speeds(self, *calls):
        src = Path(webview.__file__).read_text(encoding="utf-8")
        fn = re.search(r"^function workerSpeed\(.*?^}", src, re.S | re.M).group(0)
        js = f"{fn}\nconst R = {json.dumps(RES)};\n" \
             f"console.log(JSON.stringify({json.dumps(calls)}.map(c => workerSpeed(...c, R))));"
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_a_measurement_wins_and_the_speed_test_fills_in(self):
        log, live, rough, test, local, down, unknown = self.speeds(
            ["26", 611, "gemini-3.5-flash-lite"], [None, 611, "gemini-3.5-flash-lite"], [None, -94, "gemini-3.5-flash-lite"],
            [None, 0, "gemini-3.5-flash-lite"], [None, 0, "qwen4-35b-128k"], [None, 0, "nede"], [None, 0, "ukendt"])
        self.assertEqual([(x["v"], x["about"]) for x in (log, live, rough, test, local)],
                         [(26, False), (611, False), (94, True), (224.3, True), (41, True)])
        self.assertIn("hastighedstesten 2026-12-23 02:20", test["tip"])
        self.assertEqual([down, unknown], [None, None])


if __name__ == "__main__":
    unittest.main()
