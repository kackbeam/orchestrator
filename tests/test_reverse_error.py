"""The reverse engineering sheet: the error from the last try goes away when other files are chosen."""
import json, re, shutil, subprocess, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import check

NODE = shutil.which("node")


@unittest.skipUnless(NODE, "node is not installed")
class ReverseErrorTest(unittest.TestCase):
    def js(self, steps):
        page = check.page_script((ROOT / "webview.py").read_text(encoding="utf-8"))
        code = "\n".join(re.search(rf"^{start}.*$", page, re.M)[0] for start in (
            "const revKeep = ", "let revJob = ", "const revErr = ", r"function revNewFiles\("))
        code = f"""const esc = t => t, $ = () => null, out = []; {code}
const old = {{state: "error", at: 1, message: "old"}}, later = {{state: "error", at: 2, message: "later"}};
const draw = j => {{ revJob = j; out.push(revErr(j)); }};
{steps}; console.log(JSON.stringify(out.map(x => x.replace(/<[^>]*>/g, ""))));"""
        r = subprocess.run([NODE, "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_error_shows_until_other_files_are_chosen(self):
        self.assertEqual(self.js("draw(old); draw(old); revNewFiles(); draw(old)"), ["✘ old", "✘ old", ""])

    def test_error_from_the_next_try_shows(self):
        self.assertEqual(self.js("draw(old); revNewFiles(); draw({state: 'working', at: 2}); draw(later)"), ["✘ old", "", "✘ later"])

    def test_choosing_files_while_a_job_runs_does_not_hide_its_error(self):
        self.assertEqual(self.js("draw({state: 'working', at: 2}); revNewFiles(); draw(later)"), ["", "✘ later"])

    def test_no_job_yet(self):
        self.assertEqual(self.js("draw(null); revNewFiles(); draw(null)"), ["", ""])


if __name__ == "__main__":
    unittest.main()
