"""The worker's image tool: which vision model answers, and video read as single frames."""
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import orchestrator as o

try:
    import cv2
    import numpy
except ImportError:
    cv2 = None


class Vision(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.st = mock.Mock(proj=Path(d.name))
        self.image = Path(d.name) / "shot.png"
        self.image.write_bytes(b"png")

    def ask(self, path, loaded=(), strata=False, released=True, choice="qwen4-35b-64k", said=None):
        sent = []

        def urlopen(req, timeout=0):
            if isinstance(req, str):   # /api/ps
                return io.BytesIO(json.dumps({"models": [{"name": n} for n in loaded]}).encode())
            sent.append(json.loads(req.data))
            return io.BytesIO(json.dumps({"message": {"content": "a picture"}}).encode())

        with mock.patch.object(o.urllib.request, "urlopen", urlopen), mock.patch.object(o, "say", (said if said is not None else []).append), \
             mock.patch.object(o, "vision_choice", return_value=choice), \
             mock.patch.object(o.strata_server, "loaded", return_value=strata), \
             mock.patch.object(o.strata_server, "status", return_value={}), \
             mock.patch.object(o.strata_server, "name_of", return_value="strata-qwen4-35b-128k"), \
             mock.patch.object(o.strata_server, "release", return_value=released), \
             mock.patch.object(o.strata_server, "start", return_value=None) as start:
            return o.describe_image(self.st, path), sent, start

    def test_qwen4_answers_and_a_loaded_variant_is_used_as_it_is(self):
        (ok, _), sent, start = self.ask(self.image)
        self.assertTrue(ok)
        self.assertEqual(sent[0]["model"], "qwen4-35b-64k")
        (_, _), sent, _ = self.ask(self.image, loaded=["qwen4-35b-128k:latest"], strata=True)
        self.assertEqual(sent[0]["model"], "qwen4-35b-128k:latest")
        start.assert_not_called()

    def test_strata_frees_the_card_and_is_started_again(self):
        (ok, _), sent, start = self.ask(self.image, strata=True)
        self.assertTrue(ok)
        self.assertEqual(sent[0]["keep_alive"], 0)
        self.assertEqual(start.call_args.args[1], "strata-qwen4-35b-128k")
        (ok, text), sent, start = self.ask(self.image, strata=True, released=False)
        self.assertFalse(ok)
        self.assertEqual(sent, [])

    def test_the_small_model_runs_beside_the_worker(self):
        (ok, _), sent, start = self.ask(self.image, strata=True, choice="qwen2.5vl:7b")
        self.assertTrue(ok)
        self.assertEqual((sent[0]["model"], sent[0]["options"]), ("qwen2.5vl:7b", {"num_gpu": 0}))
        start.assert_not_called()

    def ask_cloud(self, answer, key="k", no_cloud=False, path=None):
        """hy4-flash is chosen. answer: its text, or an exception. Returns (result, calls to the cloud, calls to Ollama, log)."""
        cloud, local, said = [], [], []

        def urlopen(req, timeout=0):
            if "opencode" not in req.full_url:
                local.append(json.loads(req.data))
                return io.BytesIO(json.dumps({"message": {"content": "a local answer"}}).encode())
            cloud.append(req)
            if isinstance(answer, Exception):
                raise answer
            return io.BytesIO(json.dumps({"choices": [{"message": {"content": answer}}], "usage": {}}).encode())

        cfg = {"key": key, "key_env": "OPENCODE_GO_API_KEY", "label": "OpenCode Go", "base_url": "https://opencode.test/v1"}
        with mock.patch.object(o.urllib.request, "urlopen", urlopen), mock.patch.object(o.strata_server, "loaded", return_value=True), \
             mock.patch.object(o.strata_server, "release") as release, \
             mock.patch.multiple(o, vision_choice=lambda: "hy4-flash", cloud_config=lambda p: cfg, NO_CLOUD=no_cloud, say=said.append, ledger=mock.Mock()):
            result = o.describe_image(self.st, path or self.image)
        release.assert_not_called()   # the worker keeps the graphics card
        return result, cloud, local, said

    def test_the_cloud_model_gets_the_picture_and_answers(self):
        (ok, text), cloud, local, said = self.ask_cloud("a red button")
        self.assertEqual((ok, local), (True, []))
        self.assertIn("a red button", text)
        body = json.loads(cloud[0].data)
        self.assertEqual((body["model"], body["reasoning_effort"]), ("hy4-flash", "none"))
        self.assertEqual(body["messages"][0]["content"][1]["image_url"]["url"], "data:image/png;base64,cG5n")
        self.assertTrue(cloud[0].get_header("X-opencode-session"))
        self.assertRegex(said[-1], r"beskrevet af hy4-flash \(\d+ s\) #")

    def test_the_small_model_takes_over_from_the_cloud(self):
        for name, kw, asked in (("no network", {"answer": OSError("down")}, 1), ("empty answer", {"answer": ""}, 1),
                                ("no key", {"answer": "x", "key": ""}, 0), ("cloud turned off", {"answer": "x", "no_cloud": True}, 0)):
            with self.subTest(name):
                (ok, text), cloud, local, said = self.ask_cloud(**kw)
                self.assertTrue(ok)
                self.assertIn("a local answer", text)
                self.assertEqual((len(cloud), local[0]["model"]), (asked, "qwen2.5vl:7b"))
                self.assertIn("hy4-flash kunne ikke se på shot.png", said[0])

    def test_the_page_says_why_a_model_cannot_be_chosen(self):
        import webview
        for key, tags, want in (("", {"models": []}, ["Ikke hentet i Ollama.", "Ikke hentet i Ollama.", "OPENCODE_GO_API_KEY mangler."]),
                                ("k", {"models": [{"name": "qwen2.5vl:7b"}]}, ["Ikke hentet i Ollama.", "", ""])):
            with mock.patch.object(webview, "_http_json", return_value=tags), \
                 mock.patch.object(webview, "cloud_config", return_value={"key": key, "key_env": "OPENCODE_GO_API_KEY"}):
                self.assertEqual([m["missing"] for m in webview.vision_info()["models"]], want)

    def test_the_choice_is_saved(self):
        import orch_common
        with mock.patch.object(orch_common, "VISION_FILE", self.st.proj / "vision-model.txt"):
            self.assertEqual(orch_common.vision_choice(), "qwen4-35b-64k")
            orch_common.set_vision_choice("qwen2.5vl:7b")
            self.assertEqual(orch_common.vision_choice(), "qwen2.5vl:7b")
            self.assertRaises(ValueError, orch_common.set_vision_choice, "noget-andet")

    def test_the_log_line_names_the_kept_copy(self):
        self.image.write_bytes(b"as the model saw it")
        said = []
        with mock.patch.object(o.image_looks.uuid, "uuid4", return_value=mock.Mock(hex="1a2b3c4d" + "0" * 24)):
            (ok, _), _, _ = self.ask(self.image, said=said)
        self.assertTrue(ok)
        self.assertRegex(said[-1], r"billede shot\.png beskrevet af qwen4-35b-64k \(\d+ s\) #1a2b3c4d$")
        self.image.unlink()
        orch = self.st.proj / ".orch"
        self.assertEqual(o.image_looks.image(orch, "1a2b3c4d"), (b"as the model saw it", "image/png"))
        self.assertEqual(o.image_looks.info(orch, "1a2b3c4d")["answer"], "a picture")

    @unittest.skipUnless(cv2, "OpenCV mangler")
    def test_a_video_is_sent_as_frames_in_order(self):
        video = self.st.proj / "clip.avi"
        out = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"MJPG"), 10, (64, 48))
        for i in range(30):
            out.write(numpy.full((48, 64, 3), i * 8, numpy.uint8))
        out.release()
        frames, length = o.video_frames(video)
        self.assertEqual((len(frames), round(length)), (8, 3))
        self.assertEqual((frames[0][0], round(frames[-1][0], 1)), (0.0, 2.9))
        (ok, _), sent, _ = self.ask(video)
        self.assertTrue(ok)
        self.assertEqual(len(sent[0]["messages"][0]["images"]), 8)


if __name__ == "__main__":
    unittest.main()
