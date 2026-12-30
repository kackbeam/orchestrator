"""The task's card in the log: a model that never answered is not shown as work that was sent back. Run in node."""
import json, re, shutil, subprocess, sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import webview

INFRA = "⚠ workeren kom ikke i gang (infrastrukturfejl, ingen ændringer): 404 Not Found"
GONE = "🔀 NVIDIA nvidia/some-model svarer ikke (HTTP 404: Not Found): cloud-workeren kører på DeepSeek resten af kørslen"
SLOW = "🔀 NVIDIA some-model er for langsom (4 kald i træk): M1.T1 fortsætter lokalt på strata-a. Skyen prøves igen om 30 min"


@unittest.skipUnless(shutil.which("node"), "node mangler")
class SwitchCard(unittest.TestCase):
    def why(self, *lines):
        fn = re.search(r"^function cutWhy\(.*?^}$", webview.PAGE, re.M | re.S)[0]
        js = f"{fn}\nconsole.log(JSON.stringify({json.dumps(lines)}.reduce((w, l) => cutWhy(l, w), '')));"
        r = subprocess.run(["node", "-"], input=js, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_a_model_that_did_not_answer(self):
        self.assertEqual(self.why(INFRA, "tænkning: høj", GONE, "Cloud-review: milepæle"), "🔀 modellen svarede ikke")

    def test_a_model_that_was_too_slow(self):
        self.assertEqual(self.why("▸ read: a.py", SLOW), "🔀 modellen var for langsom")

    def test_the_same_model_tries_again(self):
        self.assertEqual(self.why(INFRA), "⚠ kom ikke i gang")

    def test_other_lines_still_mean_sent_back(self):
        self.assertEqual(self.why("▸ read: svarer ikke (x).py", "Test-review: rettes",
                                  "🔀 DeepSeek kan ikke svare nu (timeout): DeepSeek tager dette kald"), "")

    def test_the_log_still_writes_the_lines_the_page_looks_for(self):
        src = (Path(webview.__file__).parent / "orchestrator.py").read_text(encoding="utf-8")
        for part in ("🔀 {old} svarer ikke (", "🔀 {old} er for langsom (", "⚠ workeren kom ikke i gang ("):
            self.assertIn(part, src)


if __name__ == "__main__":
    unittest.main()
