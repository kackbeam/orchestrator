"""The card "Hvor hurtig er modellen nu?": the newest test of one model against its usual speed."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import webview  # noqa: E402


def row(day, run, tps=None, error=None, t_first=0.5):
    r = {"time": f"2026-12-{day} 10:00:0{run}", "run": run, "tps": tps}
    return {**r, "error": error} if error else {**r, "t_first": t_first}


class SpeedLatestTest(unittest.TestCase):
    def test_newest_test_is_kept_apart_from_the_usual_speed(self):
        x = webview.speed_latest([row(20, 1, 50), row(20, 2, 70), row(22, 1, 20), row(22, 2, 40)])
        self.assertEqual((x["now"]["tps"], x["now"]["runs"], x["usual"]), (30.0, [20, 40], 60.0))
        self.assertEqual([d["tps"] for d in x["days"]], [60.0, 30.0])

    def test_two_tests_on_the_same_day(self):
        x = webview.speed_latest([row(22, 1, 100), row(22, 1, 10)])
        self.assertEqual((x["now"]["tps"], x["usual"]), (10.0, 100.0))

    def test_first_test_has_no_usual_speed(self):
        self.assertIsNone(webview.speed_latest([row(22, 1, 10)])["usual"])

    def test_model_that_does_not_answer(self):
        x = webview.speed_latest([row(20, 1, 50), row(22, 1, error="The read operation timed out")])
        self.assertIsNone(x["now"]["tps"])
        self.assertIn("Svarer ikke", x["now"]["error"])
        self.assertEqual((x["usual"], x["days"][-1]["tps"]), (50.0, None))

    def test_error_after_a_good_run_keeps_the_good_speed(self):
        x = webview.speed_latest([row(22, 1, 50), row(22, 2, error="HTTP Error 503: x")])
        self.assertEqual((x["now"]["tps"], x["now"]["runs"]), (50.0, [50, None]))
        self.assertIn("Nede", x["now"]["error"])

    def test_error_texts(self):
        for why, word in (("HTTP Error 404: Not Found", "404"), ("HTTP Error 429: Too Many", "429"),
                          ("HTTP Error 401: Unauthorized", "API-nøglen"), ("HTTP Error 400: DEGRADED function", "Nede"),
                          ("noget andet", "noget andet")):
            self.assertIn(word, webview.speed_error(why))


if __name__ == "__main__":
    unittest.main()
