"""Reverse engineering: file types, tool downloads, the report check and the page's API."""
import base64, importlib.util, io, json, os, struct, subprocess, sys, tempfile, threading, time, unittest, zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import report_review
import reverse
import webview

ROOT = Path(__file__).resolve().parent.parent


def pe(clr=0, extra=b""):
    """A minimal 64-bit PE header."""
    head = bytearray(1024)
    head[:2] = b"MZ"
    struct.pack_into("<I", head, 0x3C, 0x80)
    head[0x80:0x84] = b"PE\0\0"
    struct.pack_into("<H", head, 0x80 + 24, 0x20B)
    struct.pack_into("<I", head, 0x80 + 24 + 112 + 14 * 8, clr)
    return bytes(head) + extra


class KindTest(unittest.TestCase):
    def kind(self, name, data):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / name
            p.write_bytes(data)
            return reverse.kind_of(p)

    def zipped(self, *names):
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            for n in names:
                z.writestr(n, "x")
        return b.getvalue()

    def test_kinds(self):
        ole = bytes.fromhex("D0CF11E0A1B11AE1") + bytes(100)
        for name, data, want in (("a.exe", pe(), "native"), ("a.exe", pe(clr=0x2000), "dotnet"),
                                 ("a.exe", pe(extra=b"NullsoftInst"), "nsis"),
                                 ("a.exe", pe(extra=b"Inno Setup Setup Data (6.2)"), "inno"),
                                 ("a.msi", ole, "msi"), ("a.doc", ole, "unknown"),
                                 ("a.apk", self.zipped("AndroidManifest.xml"), "java"),
                                 ("a.jar", self.zipped("x/Main.class"), "java"),
                                 ("a.zip", self.zipped("a.exe"), "archive"),
                                 ("a.so", b"\x7fELF" + bytes(50), "native"), ("a.txt", b"hello", "unknown"),
                                 ("mog", b"\0\0\3\xf3" + bytes(20), "amiga"), ("a.ADF", b"anything", "adf"),
                                 ("disk.img", b"DOS\0" + bytes(901116), "adf"),
                                 ("a.exe", b"MZ", "native"), ("a.exe", b"", "unknown")):
            self.assertEqual(self.kind(name, data), want, (name, want))

    def test_unity_is_seen_from_its_folder(self):
        with tempfile.TemporaryDirectory() as d:
            managed = Path(d) / "Game_Data" / "Managed"
            managed.mkdir(parents=True)
            (managed / "Assembly-CSharp.dll").write_bytes(pe(clr=1))
            (Path(d) / "Game.exe").write_bytes(pe())
            (Path(d) / "UnityCrashHandler64.exe").write_bytes(pe(extra=bytes(9000)))
            self.assertEqual(reverse.kind_of(Path(d) / "Game.exe"), "unity")
            self.assertEqual(reverse.main_program(d).name, "Assembly-CSharp.dll")

    def test_main_program_skips_helpers(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "app.exe").write_bytes(pe())
            (Path(d) / "uninstall.exe").write_bytes(pe(extra=bytes(9000)))
            self.assertEqual(reverse.main_program(d).name, "app.exe")
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "readme.txt").write_text("x")
            self.assertRaises(reverse.Problem, reverse.main_program, d)


class InstallTest(unittest.TestCase):
    def test_asset_needs_a_checksum_and_the_exact_name(self):
        pattern = reverse.TOOLS["jadx"]["asset"]
        good = {"name": "jadx-1.5.7.zip", "digest": "sha256:ab"}
        gui = {"name": "jadx-gui-1.5.7-win.zip", "digest": "sha256:cd"}
        self.assertEqual(reverse.pick_asset({"assets": [gui, good]}, pattern), good)
        self.assertRaises(reverse.Problem, reverse.pick_asset, {"assets": [gui]}, pattern)
        self.assertRaises(reverse.Problem, reverse.pick_asset, {"assets": [dict(good, digest=None)]}, pattern)

    def fake_download(self, digest, folder):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as z:
            z.writestr("bin/jadx.bat", "x")
        data = data.getvalue()
        import hashlib
        release = {"assets": [{"name": "jadx-9.9.zip", "size": len(data), "browser_download_url": "https://x/",
                               "digest": "sha256:" + (digest or hashlib.sha256(data).hexdigest())}]}
        answers = [io.BytesIO(json.dumps(release).encode()), io.BytesIO(data)]
        with mock.patch.object(reverse, "TOOLS_DIR", Path(folder)), mock.patch.object(reverse.shutil, "which", return_value=None), \
                mock.patch.object(reverse.urllib.request, "urlopen", side_effect=lambda *a, **k: answers.pop(0)):
            reverse.install("jadx", lambda text: None)
            return reverse.find_tool("jadx")

    def test_download_is_checked_before_it_is_unpacked(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertRaises(reverse.Problem, self.fake_download, "0" * 64, d)
            self.assertEqual(list(Path(d).iterdir()), [])
            self.assertEqual(self.fake_download(None, d).name, "jadx.bat")


class CreateTest(unittest.TestCase):
    def test_failure_leaves_nothing_behind(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "notes.txt"
            f.write_text("hello")
            self.assertRaises(reverse.Problem, reverse.create, f, "what?", dest_root=d, step=lambda t: None)
            self.assertEqual([p.name for p in Path(d).iterdir()], ["notes.txt"])

    def test_existing_folder_is_never_touched(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "a.exe"
            f.write_bytes(pe())
            (Path(d) / "mine").mkdir()
            (Path(d) / "mine/keep.txt").write_text("x")
            self.assertRaises(reverse.Problem, reverse.create, f, "what?", name="mine", dest_root=d, step=lambda t: None)
            self.assertTrue((Path(d) / "mine/keep.txt").exists())


class SeveralTest(unittest.TestCase):
    """Several files in one project. The decompilers are replaced; the files and the reports are real."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()

    def file(self, name, data):
        f = self.dir / name
        f.parent.mkdir(exist_ok=True)
        f.write_bytes(data)
        return f

    def create(self, files, **kw):
        def fake_run(cmd, **kw):        # Ghidra's import, which writes the facts of one program; else the real command
            if "import" not in cmd:
                return real_run(cmd, **kw) if cmd[0] == "git" else self.init(cmd)
            root, name = Path(cmd[1]).parents[1], cmd[-1]
            first = json.loads((root / "tests/target.json").read_text())["file"] == name
            (root / "work" / ("facts.json" if first else f"facts-{name}.json")).write_text(
                json.dumps({"functions": {"401000": {"imports": [], "strings": [name], "constants": [], "calls": []}}}))
            return SimpleNamespace(returncode=0, stdout="1 functions", stderr="")

        def fake_decompile(program, kind, source):
            source.mkdir(parents=True)
            (source / "A.cs").write_text("class A { }")

        real_run = reverse.run
        with mock.patch.object(reverse, "run", fake_run), mock.patch.object(reverse, "decompile", fake_decompile), \
                mock.patch.object(reverse, "need"), mock.patch.object(reverse, "rea_overview"):
            return reverse.create(files, "what?", dest_root=self.dir / "out", step=lambda t: None, **kw)

    def settings(self, dest):
        return json.loads((dest / ".orch/settings.json").read_text(encoding="utf-8"))

    def init(self, cmd):
        (Path(cmd[3]) / ".orch").mkdir()
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def report(self, dest, **claim):
        claim = {"summary": "This function does something", "confidence": "low", **claim}
        (dest / "findings/x.json").write_text(json.dumps({"claims": [claim], "open_questions": []}))
        (dest / "findings/x.md").write_text("0x401000 A.cs")
        r = subprocess.run([sys.executable, "tests/check_report.py", "--all"], cwd=dest, capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr

    def test_native_programs_have_their_own_facts(self):
        dest = self.create([self.file("a.exe", pe()), self.file("x/A.exe", pe(extra=b"2")), self.file("copy.exe", pe())])
        info = json.loads((dest / "tests/target.json").read_text())
        self.assertEqual([info["file"], *(p["file"] for p in info["more"])], ["a.exe", "A-2.exe"])      # the copy counts once
        goal = (dest / "goal.md").read_text(encoding="utf-8")
        self.assertIn("a.exe, A-2.exe", goal)
        self.assertNotIn("@@", goal)
        same = {"function": "0x401000", "evidence": [{"kind": "string", "value": "A-2.exe"}]}
        self.assertEqual(self.report(dest, program="A-2.exe", **same)[0], 0)
        self.assertEqual(self.report(dest, program="a.exe", **same)[0], 1)      # that string is in the other program
        self.assertIn("must be one of: a.exe, A-2.exe", self.report(dest, **same)[1])
        (dest / "target/A-2.exe").write_bytes(b"changed")
        self.assertIn("A-2.exe in target/ was changed", self.report(dest, program="A-2.exe", **same)[1])

    def test_source_programs_have_their_own_folder(self):
        dest = self.create([self.file("a.exe", pe(clr=1)), self.file("b.dll", pe(clr=1, extra=b"2"))])
        claim = {"symbol": "A", "evidence": [{"kind": "code", "value": "class A { }"}]}
        self.assertEqual(self.report(dest, file="b.dll/A.cs", **claim), (0, "REPORT OK (1 checked)\n"))
        self.assertEqual(self.report(dest, file="A.cs", **claim)[0], 1)

    def test_one_program_looks_as_before(self):
        dest = self.create([self.file("a.exe", pe())])
        info = json.loads((dest / "tests/target.json").read_text())
        self.assertEqual(sorted(info), ["facts_sha256", "file", "mode", "sha256"])
        self.assertEqual(self.report(dest, function="0x401000", evidence=[{"kind": "string", "value": "a.exe"}])[0], 0)

    def test_amiga_disks(self):
        from test_amiga import disk, program
        a = self.file("Game A.adf", disk({"small": program(), "c/big": program(extra=400), "snd.a": program(start=b"FORM"), "x.cel": b"pic"}))
        b = self.file("Game B.adf", disk({"y.cel": b"pic"}))
        dest = self.create([a, b])          # disk B has only data
        info = json.loads((dest / "tests/target.json").read_text())
        self.assertEqual([info["file"], *(p["file"] for p in info["more"])], ["big.elf", "small.elf"])
        self.assertEqual((dest / "target/big.elf").read_bytes()[:4], b"\x7fELF")
        self.assertEqual((dest / "work/unpacked-1-amiga/disk/x.cel").read_bytes(), b"pic")
        self.assertIn("COLOR00", (dest / "goal.md").read_text(encoding="utf-8"))
        self.assertEqual(self.settings(dest)["craft_anything"], "0")        # it cannot read this processor's code

    def test_local_only_asks_nobody_in_the_cloud(self):
        """The cheat guard would else ask Claude about a change, also with a local planner."""
        dest = self.create([self.file("a.exe", pe())], local=True, planner="claude", worker="claude:haiku")
        s = self.settings(dest)
        self.assertEqual({k: s[k] for k in ("planner", "worker", "cloud", "claude_escalate", "guard_auto", "craft_anything")},
                         {"planner": "local", "worker": "dsh", "cloud": "off", "claude_escalate": "0", "guard_auto": "0", "craft_anything": "1"})
        self.assertEqual({k: s[k] for k in ("review_milestone", "review_tests", "review_reports")}, dict.fromkeys(("review_milestone", "review_tests", "review_reports"), "0"))

    def test_the_worker_gets_the_rules_of_the_goal(self):
        for name, data, own in (("a.exe", pe(), "ghidra.py"), ("b.exe", pe(clr=1), "work\\source")):
            dest = self.create([self.file(name, data)])
            goal, rules = report_review.split_goal(dest, (dest / "goal.md").read_text(encoding="utf-8"))
            self.assertTrue(goal.endswith("Brugerens spørgsmål: what?"), goal)
            for text in (own, "ALDRIG startes", '{"claims"', "kopibeskyttelse", "check_report.py"):
                self.assertIn(text, rules)
            self.assertNotIn("Overblik:", rules)
            self.assertNotIn("Plan:", rules)
        self.assertEqual(report_review.split_goal(dest, "My own goal"), ("My own goal", ""))
        (dest / "tests/target.json").unlink()                               # not a reverse engineering project
        text = (dest / "goal.md").read_text(encoding="utf-8")
        self.assertEqual(report_review.split_goal(dest, text), (text, ""))

    def test_amiga_problems(self):
        from test_amiga import disk
        for name, data, text in (("B.adf", disk({"y.cel": b"pic"}), "kun data"), ("own.adf", bytes(901120), "own.adf: .*filsystem"),
                                 ("cut", b"\0\0\3\xf3\0\0", "cut: .*afkortet")):
            with self.assertRaisesRegex(reverse.Problem, text):
                self.create([self.file(name, data)])

    def test_amiga_disks_in_a_zip(self):
        from test_amiga import disk, program
        def unpack(path, out):
            out.mkdir(parents=True)
            for n in "AB":
                (out / f"{n}.adf").write_bytes(disk({f"game{n}": program(extra=ord(n) * 4)}))
        with mock.patch.object(reverse, "unpack_archive", unpack):
            dest = self.create([self.file("game.zip", b"7z\xbc\xaf\x27\x1c")])
        self.assertEqual(sorted(p.name for p in (dest / "target").iterdir()), ["gameA.elf", "gameB.elf"])

    def test_a_folder(self):
        self.file("my game/a.exe", pe())
        self.file("my game/b.dll", pe(extra=b"2"))
        self.file("my game/c.txt", b"text")
        dest = self.create([self.dir / "my game", self.dir / "my game/a.exe"])
        self.assertEqual((dest.name, sorted(p.name for p in (dest / "target").iterdir())), ("re-my-game", ["a.exe", "b.dll"]))

    def test_two_kinds_are_refused(self):
        with self.assertRaisesRegex(reverse.Problem, "a.exe.*b.dll"):
            self.create([self.file("a.exe", pe()), self.file("b.dll", pe(clr=1))])
        self.assertFalse((self.dir / "out").exists())


class RunTest(unittest.TestCase):
    """A command that starts another program: at the timeout both must stop."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "child.py").write_text("import time\nfor _ in range(200):\n    open('alive', 'a').write('x')\n    time.sleep(0.1)\n")
        (self.dir / "tool.cmd").write_text(f'@"{sys.executable}" child.py\n')

    def stopped(self, **kw):
        with self.assertRaises(subprocess.TimeoutExpired):
            reverse.run([self.dir / "tool.cmd"], cwd=self.dir, **kw)
        lived = (self.dir / "alive").stat().st_size
        self.assertLess(lived, 150)         # did not wait for the child to end by itself (200)
        time.sleep(0.5)
        self.assertEqual((self.dir / "alive").stat().st_size, lived)

    def test_timeout_stops_the_child_too(self):
        self.stopped(timeout=2)

    def test_cancel_stops_the_child_too(self):
        cancel = threading.Event()
        def when_started():
            while not (self.dir / "alive").exists():
                time.sleep(0.05)
            cancel.set()
        threading.Thread(target=when_started, daemon=True).start()
        self.stopped(timeout=60, cancel=cancel)

    def test_output_and_exit_code(self):
        r = reverse.run([sys.executable, "-c", "import sys; print('æ\\nb'); print('no', file=sys.stderr); sys.exit(3)"], timeout=60,
                        env=dict(os.environ, PYTHONIOENCODING="utf-8"))
        self.assertEqual((r.returncode, r.stdout, r.stderr), (3, "æ\nb\n", "no\n"))

    def test_an_error_stops_the_extra_overview(self):
        """REA works in the folder that is deleted after an error."""
        seen = []
        def overview(program, kind, out, cancel):
            seen.append(cancel.wait(10))
        (self.dir / "a.exe").write_bytes(pe())
        with mock.patch.object(reverse, "rea_overview", overview), mock.patch.object(reverse, "need", side_effect=reverse.Problem("no Ghidra")):
            with self.assertRaisesRegex(reverse.Problem, "no Ghidra"):
                reverse.create([self.dir / "a.exe"], "what?", dest_root=self.dir / "out", step=lambda t: None)
        self.assertEqual(seen, [True])
        self.assertFalse((self.dir / "out").exists())


class GhidraToolTest(unittest.TestCase):
    """The saved code of a program (tools/ghidra.py). Ghidra itself is replaced."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        spec = importlib.util.spec_from_file_location("ghidra_tool", reverse.TEMPLATE / "tools/ghidra.py")
        self.g = importlib.util.module_from_spec(spec)
        with mock.patch.object(sys, "dont_write_bytecode", True):
            spec.loader.exec_module(self.g)
        self.g.ROOT, self.g.WORK = root, root / "work"
        for d in ("target", "tests", "work"):
            (root / d).mkdir()
        (root / "target/a.exe").write_bytes(b"MZ")
        (root / "tests/target.json").write_text('{"file": "a.exe"}')
        f = lambda name, calls=(), strings=(), constants=(): {"name": name, "size": 9, "calls": list(calls), "imports": ["ReadFile"],
                                                              "strings": list(strings), "constants": list(constants)}
        self.data = {"language": "x86", "strings": [{"address": "500", "text": "Hi\nyou", "used_by": ["401000"]}], "functions": {
            "401000": f("main", ["402000"], ["Hi\nyou"], [f"0x{i:x}" for i in range(99)]), "402000": f("sub"), "403000": f("slow")}}
        self.asked = []

    def ghidra(self, mode, request):
        self.asked.append(request["action"])
        if request["action"] == "facts":
            Path(request["out"]).write_text(json.dumps(self.data), encoding="utf-8")
            Path(request["code"]).write_text("".join(json.dumps([a, f"\nvoid f_{a}(void)\r\n{{ }}\n"]) + "\n" for a in ("401000", "402000")), encoding="utf-8")
            return ""
        return "from Ghidra"

    def tool(self, name, *args):
        with mock.patch.object(self.g, "run_ghidra", self.ghidra), mock.patch("sys.stdout", io.StringIO()) as out:
            getattr(self.g, "cmd_" + name)(*args)
        return out.getvalue()

    def test_every_function_can_be_read_without_ghidra(self):
        self.tool("import")
        folder = self.g.WORK / "code/a.exe"
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["0x401000.c", "0x402000.c", "_functions.txt", "_strings.txt"])
        text = (folder / "0x401000.c").read_text(encoding="utf-8")
        for part in ("// function 0x401000 main\n", '// calls: ["0x402000"]', '// import: ["ReadFile"]', '// string: ["Hi\\nyou"]',
                     "39 more, see info", "\nvoid f_401000(void)\n{ }\n"):
            self.assertIn(part, text)
        self.assertIn('// callers: ["0x401000"]', (folder / "0x402000.c").read_text(encoding="utf-8"))
        self.assertIn("used by: 0x401000", (folder / "_strings.txt").read_text(encoding="utf-8"))
        self.assertEqual(list(self.g.WORK.glob("*.jsonl")), [])

    def test_ghidra_only_starts_for_a_function_without_saved_code(self):
        self.tool("import")
        out = self.tool("decompile", ["0x401000", "0x402000"])
        self.assertIn("void f_401000", out)
        self.assertIn("void f_402000", out)
        self.assertEqual(self.asked, ["facts"])
        self.assertIn("from Ghidra", self.tool("decompile", ["0x401000", "0x403000"]))
        self.assertEqual(self.asked, ["facts", "decompile"])


class RootTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()

    def test_empty_means_next_to_the_orchestrator(self):
        self.assertEqual(reverse.check_root(""), reverse.HERE.parent)
        self.assertEqual(reverse.check_root(None), reverse.HERE.parent)

    def test_new_and_quoted_folders_are_fine(self):
        self.assertEqual(reverse.check_root(f'"{self.dir / "new"}"'), self.dir / "new")
        self.assertFalse((self.dir / "new").exists())

    def test_bad_folders_are_refused(self):
        (self.dir / "file").write_text("x")
        (self.dir / "proj/.orch").mkdir(parents=True)
        (self.dir / "proj/.orch/plan.json").write_text("{}")
        for bad in ("Analyser", r"\\server\share", self.dir / "file", self.dir / "proj", self.dir / "proj/sub", reverse.HERE / "x"):
            self.assertRaises(reverse.Problem, reverse.check_root, bad)

    def test_failure_removes_the_folders_it_made_and_no_others(self):
        f = self.dir / "notes.txt"
        f.write_text("hello")
        (self.dir / "mine").mkdir()
        for root in (self.dir / "a/b", self.dir / "mine"):
            self.assertRaises(reverse.Problem, reverse.create, f, "what?", dest_root=root, step=lambda t: None)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["mine", "notes.txt"])


class PlannerTest(unittest.TestCase):
    def test_choices(self):
        ps, m = reverse.planner_settings, reverse.CLOUD_MODELS["nvidia"][0]
        self.assertEqual(ps(""), {})
        self.assertEqual(ps(None), {})
        self.assertEqual(ps("local"), {"planner": "local"})
        self.assertEqual(ps("claude:haiku"), {"planner": "claude", "claude_model": "haiku"})
        self.assertEqual(ps(f"nvidia:{m}"), {"planner": "nvidia", "nvidia_planner_model": m})
        g = reverse.CLOUD_MODELS["gemini"][0]
        self.assertEqual(ps(f"gemini:{g}"), {"planner": "gemini", "gemini_planner_model": g})
        self.assertEqual(ps("local:q-64k:latest"), {"planner": "local", "local_model": "q-64k:latest"})
        for bad in ("local:a b", "x", ":opus", "claude:gpt", "nvidia:none", "gemini:none", f"nvidia:{g}", "deepseek:x", "--local"):
            self.assertRaises(reverse.Problem, ps, bad)


class WorkerTest(unittest.TestCase):
    def test_choices(self):
        ws, m = reverse.worker_settings, reverse.CLOUD_MODELS["nvidia"][0]
        self.assertEqual(ws(""), {})
        self.assertEqual(ws("claude"), {"worker": "claude", "claude_worker_model": "opus"})
        self.assertEqual(ws("deepseek")["cloud_provider"], "deepseek")
        self.assertEqual(ws(f"nvidia:{m}"), {"worker": "dsh", "cloud": "only", "cloud_provider": "nvidia", "cloud_model": m})
        g = reverse.CLOUD_MODELS["gemini"][0]
        self.assertEqual(ws(f"gemini:{g}"), {"worker": "dsh", "cloud": "only", "cloud_provider": "gemini", "cloud_model": g})
        self.assertEqual(ws("local:q-64k:latest"), {"worker": "dsh", "cloud": "off", "dsh_model": "q-64k:latest"})
        for bad in ("x", ":a", "claude:sonnet", "nvidia", "nvidia:none", "deepseek:x", "local:a b", "local:x\ny"):
            self.assertRaises(reverse.Problem, ws, bad)

    def test_tests_are_reviewed_in_new_projects(self):
        s = json.loads((reverse.TEMPLATE / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual((s["review_tests"], s["review_reports"], s["review_milestone"]), ("1", "1", "0"))
        for k in ("review_tests", "review_reports"):
            self.assertIn(s[k], webview.SETTINGS_SPEC[k][1])

    def test_settings_are_accepted_by_the_page(self):
        for c in ("deepseek", "claude:haiku", "nvidia:" + reverse.CLOUD_MODELS["nvidia"][0], "gemini:" + reverse.CLOUD_MODELS["gemini"][0], "local:q:latest"):
            for k, v in reverse.worker_settings(c).items():
                kind, allowed = webview.SETTINGS_SPEC[k]
                self.assertTrue(v in allowed if kind == "choice" else webview.MODEL_RE.match(v), (c, k, v))


class FolderTest(unittest.TestCase):
    NATIVE, NET = pe(), pe(clr=1)

    def pick(self, *files):
        return reverse.choose_programs([(name, size, head) for name, size, head in files])

    def test_the_main_program_comes_first(self):
        N, S = self.NATIVE, self.NET
        for files, want in (
                ([("unins000.exe", 99, N), ("a.dll", 50, N), ("b.exe", 10, N), ("vcruntime140.dll", 80, N)], ["b.exe", "a.dll"]),
                ([("setup.exe", 9, N), ("data.cab", 99, b"MSCF")], ["setup.exe"]),
                ([("App.exe", 9, N), ("App.dll", 5, S), ("Mine.dll", 7, S), ("native.dll", 70, N), ("System.Core.dll", 90, S)], ["App.dll", "Mine.dll"]),
                ([("G.exe", 9, N), ("G_Data/Managed/Assembly-CSharp.dll", 5, S), ("G_Data/Managed/Other.dll", 7, S)], ["G_Data/Managed/Assembly-CSharp.dll"]),
                ([("lib.so", 9, b"\x7fELF"), ("a.apk", 5, b"PK")], ["a.apk"]),
                ([("x/B.adf", 9, b"DOS"), ("x/A.adf", 9, b"DOS"), ("x/mog", 99, b"\0\0\3\xf3")], ["x/A.adf", "x/B.adf"]),
                ([("b.zip", 9, b"PK"), ("fake.dll", 5, b"text")], ["b.zip"]), ([("System.Web.dll", 5, S)], ["System.Web.dll"]), ([("a.txt", 5, b"")], [])):
            self.assertEqual(self.pick(*files), (want, len(want)))
        many = self.pick(*((f"{i:02}.exe", 100 - i, N) for i in range(30)))
        self.assertEqual((many[0][0], len(many[0]), many[1]), ("00.exe", reverse.FOLDER_MAX, 30))

    def test_folders_on_disk(self):
        from test_amiga import program
        with tempfile.TemporaryDirectory() as t:
            d = Path(t).resolve()
            for name, data in (("sub/mog", program()), ("snd", program(start=b"FORM")), ("read me.txt", b"x"), (".git/a.exe", self.NATIVE)):
                (d / name).parent.mkdir(exist_ok=True)
                (d / name).write_bytes(data)
            self.assertEqual(reverse.folder_programs(d), ([str(d / "sub/mog")], 1))
            (d / "a.exe").write_bytes(self.NATIVE)
            self.assertEqual(reverse.folder_programs(d), ([str(d / "a.exe")], 1))
            (d / "none").mkdir()
            self.assertRaises(reverse.Problem, reverse.folder_programs, d / "none")
            with mock.patch.object(reverse, "FOLDER_FILES", 2):
                self.assertRaisesRegex(reverse.Problem, "mindre mappe", reverse.folder_programs, d)
            h, post = SimpleNamespace(headers={}, client_address=("1.2.3.4", 1)), "/api/reverse/folder"
            self.assertEqual(webview.reverse_post(h, post, {"path": str(d)}), (200, {"paths": [str(d / "a.exe")], "found": 1}))
            for bad in ("", "x", r"\\server\share", str(d / "missing"), str(d / "a.exe"), str(d / "none")):
                self.assertEqual(webview.reverse_post(h, post, {"path": bad})[0], 400, bad)

    def test_folder_from_another_device(self):
        row = lambda name, data: [name, len(data), base64.b64encode(data).decode()]
        ask = lambda rows: webview.reverse_folder_pick(json.dumps(rows).encode())
        self.assertEqual(ask([row("g/a.exe", self.NATIVE), row("g/b.zip", b"PK")]), (200, {"paths": ["g/a.exe"], "found": 1}))
        for bad in ([], [row("a.txt", b"x")], [["a.exe"]], [["a.exe", 1, "%"]], 5, [["a.exe", "x", ""]]):
            self.assertEqual(ask(bad)[0], 400, bad)
        self.assertEqual(webview.reverse_folder_pick(b"{")[0], 400)


class BrowseTest(unittest.TestCase):
    def test_lists_folders_and_programs_only(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t).resolve()
            for n in ("b", "A", ".git", "$x"):
                (d / n).mkdir()
            for n in ("game.EXE", "secret.txt"):
                (d / n).write_text("x")
            r = reverse.browse(str(d), files=True)
            self.assertEqual((r["path"], r["up"]), (str(d), str(d.parent)))
            self.assertEqual((r["dirs"], [f["name"] for f in r["files"]]), (["A", "b"], ["game.EXE"]))
            self.assertEqual(reverse.browse(str(d))["files"], [])
            for p in (d / "game.EXE", d / "missing/deeper"):     # a file or a missing folder: the nearest one above
                self.assertEqual(reverse.browse(str(p))["path"], str(d))

    def test_new_folder(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t).resolve()
            self.assertEqual(reverse.make_folder(str(d), " Mine æøå 1.2 "), str(d / "Mine æøå 1.2"))
            self.assertTrue((d / "Mine æøå 1.2").is_dir())
            for bad in ("", "  ", "..", "a/b", "..\\x", "C:", "nul", "x.", "a" * 101, None, "Mine æøå 1.2"):
                self.assertRaises(reverse.Problem, reverse.make_folder, str(d), bad)
            for parent in ("", "relative", r"\\server\share", str(d / "missing")):
                self.assertRaises(reverse.Problem, reverse.make_folder, parent, "x")
            self.assertEqual([p.name for p in d.iterdir()], ["Mine æøå 1.2"])

    def test_drive_root_and_odd_paths(self):
        root = Path(reverse.HERE.anchor)
        self.assertEqual(reverse.browse(str(root))["up"], "")
        gone = next(f"{c}:\\x" for c in "ZYXWVUTS" if not Path(f"{c}:\\").exists())
        for odd in (gone, "", None, r"\\server\share", "relative"):
            self.assertTrue(Path(reverse.browse(odd)["path"]).is_relative_to(Path.home()))


class UploadTest(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = Path(t.name) / "re-uploads"
        p = mock.patch.object(reverse, "UPLOADS", self.dir)
        p.start()
        self.addCleanup(p.stop)

    def test_pieces_become_the_file(self):
        a = reverse.upload("Min app.apk", 10, 0, b"01234")
        self.assertEqual((a["size"], a["path"]), (5, ""))
        for _ in range(2):      # the same piece again: its answer got lost
            b = reverse.upload("Min app.apk", 10, 5, b"56789", a["id"])
            self.assertEqual(Path(b["path"]).read_bytes(), b"0123456789")
        self.assertEqual(Path(b["path"]), self.dir / a["id"] / "Min app.apk")
        reverse.upload("Min app.apk", 10, 0, b"01234", a["id"])     # a late copy of the first piece
        self.assertEqual(Path(b["path"]).read_bytes(), b"0123456789")

    def test_bad_pieces_are_refused(self):
        uid = reverse.upload("a.exe", 10, 0, b"0123")["id"]
        for total, offset, data, i in ((0, 0, b"", ""), (10, 5, b"x", ""), (10, 5, b"x", uid), (10, 4, b"1234567", uid),
                                       (10, -1, b"x", uid), (10, 4, b"", uid), (10, 4, b"x", ".."), (10, 4, b"x", "0" * 16)):
            self.assertRaises(reverse.Problem, reverse.upload, "a.exe", total, offset, data, i)
        with mock.patch.object(reverse.shutil, "disk_usage", return_value=SimpleNamespace(free=2**30)):
            self.assertRaises(reverse.Problem, reverse.upload, "a.exe", 10, 0, b"x")
        self.assertEqual([p.name for p in self.dir.iterdir()], [uid])

    def test_names_stay_inside_the_folder(self):
        for name, safe in (("..\\..\\x.exe", "x.exe"), ("a/b:c?.apk", "b_c_.apk"), ("nul.exe", "_nul.exe"), ("", "program"),
                           ("..", "program"), ("a" * 300 + ".msi", "a" * 100 + ".msi"), ("æøå 1.2.zip", "æøå 1.2.zip")):
            self.assertEqual(reverse.upload_name(name), safe)

    def test_only_sent_files_are_deleted(self):
        own = self.dir.parent / "own.exe"
        own.write_bytes(b"x")
        reverse.drop_upload(own)
        self.assertTrue(own.exists())
        sent = Path(reverse.upload("a.exe", 1, 0, b"x")["path"])
        reverse.drop_upload(sent)
        self.assertFalse(sent.parent.exists())
        old = Path(reverse.upload("a.exe", 1, 0, b"x")["path"]).parent
        reverse.os.utime(old, (1, 1))
        new = Path(reverse.upload("b.exe", 1, 0, b"x")["path"]).parent      # clears out what was left behind
        self.assertEqual(list(self.dir.iterdir()), [new])


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        spec = importlib.util.spec_from_file_location("check_report", ROOT / "reverse_template/tests/check_report.py")
        self.m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.m)
        self.m.ROOT = Path(self.dir.name)
        (self.m.ROOT / "work/source").mkdir(parents=True)
        (self.m.ROOT / "secret.cs").write_text("class Secret { int hidden = 12345; }")
        (self.m.ROOT / "work/source/Wing.cs").write_text("class Wing {\n\tfloat Lift(float v) {\n\t\treturn  v * v * 0.5f;\n\t}\n}")

    def errors(self, **change):
        claim = dict({"file": "Wing.cs", "symbol": "Wing.Lift", "summary": "Lift grows with speed squared", "confidence": "high",
                      "evidence": [{"kind": "code", "value": "return v * v * 0.5f;"}]}, **change)
        report = self.m.ROOT / "wing.json"
        report.write_text(json.dumps({"claims": [claim], "open_questions": []}))
        report.with_suffix(".md").write_text("Wing.cs beregner opdrift")
        return self.m.check(report, None)

    def test_source_claims(self):
        self.assertEqual(self.errors(), [])
        self.assertEqual(self.errors(file="work\\source\\Wing.cs"), [])
        self.assertTrue(self.errors(evidence=[{"kind": "code", "value": "return v * 42f;"}]))
        self.assertTrue(self.errors(evidence=[]))
        self.assertTrue(self.errors(symbol="Wing.Drag"))
        self.assertTrue(self.errors(file="Missing.cs"))

    TWO = """class Wing {
	[Range(0f, 1f)] public float area = 0.25f;
	private string[] names = new string[2] { "left", "}right" };
	float Lift(float v) { if (v > 1f) { return v * v * 0.5f; } return 0f; }
	float Drag(float v) { return v * v * 0.02f; }
	void Reset() { area = 1f; }
}"""

    def test_a_quote_must_come_from_the_named_method(self):
        (self.m.ROOT / "work/source/Wing.cs").write_text(self.TWO)
        quote = lambda *v, **k: self.errors(evidence=[{"kind": "code", "value": x} for x in v], **k)
        self.assertEqual(quote("return v * v * 0.5f;", "public float area = 0.25f;", '"left", "}right"', "class Wing"), [])
        wrong = quote("return v * v * 0.02f;")
        self.assertEqual(len(wrong), 1)
        self.assertIn("Drag", wrong[0])
        self.assertEqual(quote("void Reset() { area = 1f; }", symbol="Wing.area"), [])     # it uses the field the claim is about
        self.assertTrue(quote("return v * v * 0.02f;", symbol="Wing.area"))
        self.assertTrue(quote("return v * v * 0.02f;", symbol="Wing"))                     # a class name is no way around it

    def test_a_file_that_cannot_be_read_is_not_held_against_the_report(self):
        (self.m.ROOT / "work/source/Wing.cs").write_text(self.TWO + "\n}")
        self.assertEqual(self.errors(evidence=[{"kind": "code", "value": "return v * v * 0.02f;"}]), [])

    def test_members_of_java_and_csharp(self):
        names = lambda code: [(n, c) for _, _, n, c in self.m.members(code)]
        self.assertEqual(names("""@Metadata(d1 = {"a{"}, d2 = {"()V"}, k = 1)
public final class A<T extends List<T>> extends B {
    static final int[] T = {1, 2};
    private final char c = '{';
    private final Runnable r = new Runnable() { @Override public void run() { tick(); } };
    @Override // B
    public void go() throws IOException { if (a) { b(); } else { new C(() -> { d(); }); } }
}"""), [("T", False), ("c", False), ("r", False), ("run", True), ("go", True)])
        self.assertEqual(names("""namespace N { public class A : B<int> where T : class {
 public int P { get { return 1; } set { q = value; } }
 public float Speed => v * 2f;
 public IEnumerator<T> All<T>(T[] v) where T : class { yield return $"{v[0]}"; string p = @"C:\\"; int Local(int k) { return k; } }
}}"""), [("P", True), ("Speed", True), ("All", True), ("Local", True)])

    def test_no_file_outside_the_source_folder(self):
        self.assertTrue(self.errors(file="../../secret.cs", symbol="Secret", evidence=[{"kind": "code", "value": "int hidden = 12345;"}]))


class ApiTest(unittest.TestCase):
    def handler(self, host="localhost:8765", addr="127.0.0.1", **headers):
        return SimpleNamespace(headers={"Host": host, **headers}, client_address=(addr, 1))

    def test_file_dialog_only_opens_for_the_pc_itself(self):
        self.assertTrue(webview.on_this_pc(self.handler()))
        for h in (self.handler(host="pc.example.ts.net"), self.handler(addr="192.168.1.5"),
                  self.handler(**{"X-Forwarded-For": "100.1.2.3"})):
            self.assertFalse(webview.on_this_pc(h))
            with mock.patch.object(reverse, "pick_files") as pick:
                self.assertEqual(webview.reverse_post(h, "/api/reverse/browse", {})[0], 409)
                pick.assert_not_called()

    def test_create_and_install(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(reverse, "spawn") as spawn, \
                mock.patch.object(reverse, "JOB_FILE", Path(d) / "job.json"):
            f = Path(d) / "a.exe"
            f.write_bytes(pe())
            post = lambda path, **b: webview.reverse_post(self.handler(), "/api/reverse/" + path, b)[0]
            self.assertEqual(post("create", file=str(f), question=""), 400)
            self.assertEqual(post("create", file="a.exe", question="x"), 400)
            self.assertEqual(post("create", file=r"\\server\share\a.exe", question="x"), 400)
            self.assertEqual(post("install", tool="evil"), 400)
            spawn.assert_not_called()
            self.assertEqual(post("create", file=f'"{f}"', question="--local", name="--job"), 200)
            self.assertEqual(spawn.call_args[0][0], ["create", "--name=--job", "--", str(f), "--local"])
            g = Path(d) / "b.dll"
            g.write_bytes(pe())
            self.assertEqual(post("create", files=[str(f), f'"{g}"', "", str(f)], question="x"), 200)     # doubles count once
            self.assertEqual(spawn.call_args[0][0], ["create", "--", str(f), str(g), "x"])
            self.assertEqual(post("create", files=[str(f), str(Path(d) / "missing.dll")], question="x"), 400)
            self.assertEqual(post("create", files=[], question="x"), 400)
            many = [Path(d) / f"{i}.dll" for i in range(reverse.FILES_MAX + 1)]
            for m in many:
                m.write_bytes(pe())
            self.assertEqual(post("create", files=[str(m) for m in many], question="x"), 400)
            self.assertEqual(post("create", file=str(f), question="x", root="relative"), 400)
            self.assertEqual(post("create", file=str(f), question="x", root=str(Path(d) / "-- ny")), 200)
            self.assertEqual(spawn.call_args[0][0], ["create", f"--root={(Path(d) / '-- ny').resolve()}", "--", str(f), "x"])
            self.assertEqual(post("create", file=str(f), question="x", planner="claude:evil"), 400)
            self.assertEqual(post("create", file=str(f), question="x", worker="claude:sonnet"), 400)
            self.assertEqual(post("create", file=str(f), question="x", planner="claude:opus", worker="local:a-64k:latest"), 200)
            self.assertEqual(spawn.call_args[0][0], ["create", "--planner=claude:opus", "--worker=local:a-64k:latest", "--", str(f), "x"])
            self.assertEqual(post("create", file=str(f), question="x", rules="a" * 4001), 400)
            self.assertEqual(post("create", file=str(f), question="x", rules=' --local\nBrug ikke "REA" '), 200)
            self.assertEqual(spawn.call_args[0][0], ["create", '--rules=--local\nBrug ikke "REA"', "--", str(f), "x"])
            reverse.write_job({"state": "working", "at": webview.time.time()})
            self.assertEqual(post("install", tool="jadx"), 409)
            reverse.write_job({"state": "working", "at": 1})     # never got going
            self.assertEqual(webview.reverse_job()["state"], "error")


if __name__ == "__main__":
    unittest.main()
