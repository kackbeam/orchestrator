"""Craft Anything for the workers: the filter lets reading tools through, and only inside the project.

No model call. The last class runs against craft-anything-cli and is skipped when it is not installed.
Run: python -m unittest tests.test_craft_proxy
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import craft_proxy as c  # noqa: E402
import orchestrator as o  # noqa: E402
import webview  # noqa: E402


def call(name, **args):
    return {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}


class FilterTest(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name).resolve()

    def test_only_reading_tools_pass(self):
        self.assertIsNone(c.refusal(call("native_strings_find", pattern="C++ \\d+"), self.root))
        for name in ("core_evidence_export", "core_report_save", "build_file_write", "settings_set", "enable_toolset"):
            self.assertIn("not available", c.refusal(call(name), self.root))
        self.assertIsNotNone(c.refusal({"id": 1, "method": "resources/read"}, self.root))
        self.assertIsNone(c.refusal({"method": "notifications/initialized"}, self.root))

    def test_only_files_in_the_project(self):
        inside = (str(self.root / "a.exe"), "work\\a.exe", "work/a.exe")
        outside = ("..\\a.exe", "work/../../a.exe", "C:\\Windows\\notepad.exe", str(self.root) + "2\\a.exe", "\\\\server\\x\\a.exe")
        for p in inside:
            self.assertIsNone(c.refusal(call("core_target_open", path=p), self.root), p)
        for p in outside:
            self.assertIn("inside the project", c.refusal(call("core_target_open", path=p), self.root) or "", p)
        # an absolute path is refused whatever the parameter is called
        self.assertIsNotNone(c.refusal(call("core_overview_show", document="C:\\Windows\\notepad.exe"), self.root))

    def test_a_relative_path_under_another_name(self):
        for key, value in (("file", "..\\a.exe"), ("target", "../../a.exe"), ("output_dir", "\\Windows\\a.exe")):
            self.assertIsNotNone(c.refusal(call("core_overview_show", **{key: value}), self.root), key)
        for key, value in (("file", "work/a.exe"), ("pattern", "../"), ("query", "/api/users"), ("address", "0x401000")):
            self.assertIsNone(c.refusal(call("core_overview_show", **{key: value}), self.root), key)

    def test_relative_paths_become_absolute(self):
        msg = c.absolute_path(call("core_target_open", path="work/a.exe"), self.root)
        self.assertEqual(msg["params"]["arguments"]["path"], str(self.root / "work" / "a.exe"))


class SettingTest(unittest.TestCase):
    def test_page_accepts_it_and_new_reverse_projects_have_it(self):
        self.assertEqual(webview.clean_settings({"craft_anything": "1"}), ({"craft_anything": "1"}, None))
        s = json.loads((ROOT / "reverse_template" / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(s["craft_anything"], "1")

    def test_off_by_default_without_the_program_and_with_hermes(self):
        def on(value, worker="dsh", cli="x"):
            with mock.patch.dict(os.environ, {"ORCH_CRAFT_ANYTHING": value}), \
                 mock.patch.object(o, "WORKER", worker), mock.patch.object(c, "find_cli", lambda: cli):
                return o.craft_on()
        self.assertEqual([on(""), on("0"), on("1"), on("1", "claude")], [False, False, True, True])
        self.assertEqual([on("1", "hermes"), on("1", cli=None)], [False, False])


@unittest.skipUnless(c.find_cli() and os.name == "nt", "craft-anything-cli is not installed")
class RealServerTest(unittest.TestCase):
    def test_reads_a_program_and_refuses_the_rest(self):
        with tempfile.TemporaryDirectory() as t:
            shutil.copy(os.path.join(os.environ["SystemRoot"], "System32", "where.exe"), Path(t) / "a.exe")
            exe, args = c.server_command(t)
            msgs = [{"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
                        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}},
                    {"jsonrpc": "2.0", "method": "notifications/initialized"},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, call("core_target_open", path="a.exe"),
                    dict(call("core_evidence_export", path=str(Path(t) / "x.json")), id=3)]
            p = subprocess.Popen([exe, *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            got = {}
            try:
                for m in msgs:      # one at a time, as a client does
                    p.stdin.write(json.dumps(m).encode() + b"\n")
                    p.stdin.flush()
                    while "id" in m and m["id"] not in got:
                        line = p.stdout.readline()
                        self.assertTrue(line, "the server stopped")
                        r = json.loads(line)
                        got[r.get("id")] = r
            finally:
                p.stdin.close()
                p.wait(30)
                p.stdout.close()
            self.assertEqual({x["name"] for x in got[2]["result"]["tools"]}, set(c.ALLOWED))
            self.assertIn("A Windows program", json.dumps(got[1]))
            self.assertIn("error", got[3])
            self.assertEqual([f.name for f in Path(t).iterdir()], ["a.exe"])


if __name__ == "__main__":
    unittest.main()
