"""clean_test: prose in a plan's test command must not be run as commands."""
import os
import unittest

os.environ.setdefault("ORCH_WEB", "0")
import orchestrator as o  # noqa: E402


class CleanTest(unittest.TestCase):
    def test_plain_command_is_unchanged(self):
        for t in [r"python tests\test_x.py", r"python a.py; if ($LASTEXITCODE -ne 0) { exit 1 }; python b.py"]:
            self.assertEqual(o.clean_test(t), (t, []))

    def test_prose_is_dropped(self):
        t = (r"python tests\test_m35.py -> exit 0; M35 OK; findings/test_m35.txt slutter med OK; "
             r"python tools\guard.py --check -> RENT OK")
        cmd, dropped = o.clean_test(t)
        self.assertEqual(cmd, r"python tests\test_m35.py; if ($LASTEXITCODE -ne 0) { exit 1 }; python tools\guard.py --check")
        self.assertTrue(any("findings/test_m35.txt" in d for d in dropped))   # would open Notepad

    def test_bridge_script_is_replaced_by_the_real_test(self):
        cmd, _ = o.clean_test(r"python .orch\logs\bridge\koer_test.py -> python tests\test_m32.py -> exit 0")
        self.assertEqual(cmd, r"python tests\test_m32.py")

    def test_only_prose_is_left_alone(self):
        self.assertEqual(o.clean_test("Det skal printe OK"), ("Det skal printe OK", []))


if __name__ == "__main__":
    unittest.main()
