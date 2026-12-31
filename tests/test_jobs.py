"""🧰 I gang lige nu: which programs are listed, what they are called, and that no key is shown."""
import sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import jobs

PS = ('C:\\WINDOWS\\System32\\WindowsPowerShell\\v1.0\\powershell.exe -NoLogo -NoProfile -NonInteractive -Command "[Console]::OutputEncoding = '
      '[System.Text.UTF8Encoding]::new($false); $OutputEncoding = [System.Text.UTF8Encoding]::new($false); %s"')
DSH = '"C:\\x\\DeepSeek Harness\\DeepSeek Harness.exe" --expose-internals cli.js'


def proc(pid, parent, name, cmd="", started=None, cpu=0, mem=1000):
    return {"pid": pid, "parent": parent, "name": name, "cmd": cmd, "started": started if started is not None else 100 + pid, "cpu": cpu, "mem": mem}


# As seen in a real run: page -> run -> run -> cmd -> dsh -> dsh -> dsh -> powershell -> python -> cmd -> java
REAL = [proc(1, 0, "pythonw.exe", "pythonw orchestrator.py web --wait --auto"),
        proc(2, 1, "python.exe", 'python C:\\o\\orchestrator.py run "C:\\my games\\moon"'), proc(3, 2, "python.exe", 'python C:\\o\\orchestrator.py run "C:\\my games\\moon"'),
        proc(4, 3, "cmd.exe", 'cmd.exe /c ""C:\\x\\dsh.cmd" --profile headless"'), proc(5, 4, "DeepSeek Harness.exe", DSH), proc(6, 5, "DeepSeek Harness.exe", DSH), proc(7, 6, "DeepSeek Harness.exe", DSH),
        proc(8, 7, "powershell.exe", PS % "python tools\\ghidra.py decompile --program mog.elf 0x400d5c | Select-Object -First 15"),
        proc(9, 8, "python.exe", "python tools\\ghidra.py decompile --program mog.elf 0x400d5c"), proc(10, 9, "cmd.exe", "cmd.exe /c analyzeHeadless.bat"), proc(11, 10, "java.exe", "java ghidra", mem=5000),
        proc(12, 5, "python.exe", 'python C:\\o\\craft_proxy.py "C:\\my games\\moon"'), proc(13, 12, "craft-anything-cli.exe", "craft mcp"),
        proc(14, 7, "powershell.exe", PS % "python tools\\ghidra.py info 0x1"), proc(15, 14, "python.exe", "python tools\\ghidra.py info 0x1"),
        proc(16, 1, "git.exe", "git status"), proc(17, 3, "conhost.exe"), proc(18, 0, "notepad.exe", "notepad.exe")]


class Jobs(unittest.TestCase):
    def build(self, rows, roots=None, rate=None, now=1000):
        return jobs.build(rows, roots or {1: ""}, now, rate)

    def test_a_real_run(self):
        out = self.build(REAL)
        self.assertEqual([(j["project"], j["title"]) for j in out],
                         [("moon", "Workeren (dsh)"), ("moon", "Ghidra: decompile --program mog.elf 0x400d5c"), ("moon", "Ghidra: info 0x1"),
                          ("moon", "Craft Anything (værktøjer, som workeren kan bruge)")])
        self.assertEqual(out[1]["mem"], 1000 * 3 + 5000)            # Java and the steps between count with the command
        self.assertEqual([j["queued"] for j in out], [False, False, True, False])   # one Ghidra at a time

    def test_a_run_from_a_terminal_is_listed_once(self):
        self.assertEqual(self.build(REAL, {1: "", 3: "moon"}), self.build(REAL))
        self.assertEqual({j["project"] for j in self.build([p for p in REAL if p["pid"] > 2], {3: "moon"})}, {"moon"})

    def test_a_reused_pid_is_not_a_child(self):
        self.assertEqual(self.build([proc(1, 0, "pythonw.exe", started=500), proc(2, 1, "java.exe", "java x", started=100)]), [])

    def test_processor_use_is_summed(self):
        self.assertIsNone(self.build(REAL)[1]["cores"])
        self.assertEqual(self.build(REAL, rate={8: .5, 11: 1.5})[1]["cores"], 2)

    def test_an_ordinary_command_and_the_other_tools(self):
        d = lambda name, cmd: jobs.describe(proc(1, 0, name, cmd))[2]
        self.assertEqual(d("powershell.exe", PS % "npm test -- --run"), "npm test -- --run")
        self.assertEqual(d("python.exe", "python C:\\o\\bench.py worker --kind local"), "Modeltest")
        self.assertEqual(d("python.exe", "python C:\\o\\docs_sync.py"), "Opdaterer README og wiki")
        self.assertEqual(d("adb.exe", "adb logcat"), "adb")

    def test_no_key_is_shown(self):
        for cmd in ("x --api-key abcd1234efgh", "curl http://h/?k=abcd1234efgh", "$env:NVIDIA_API_KEY='abcd1234efgh'; x", "x --token=abcd1234efgh",
                    'curl -H "Authorization: Bearer abcd1234efgh"', "x sk-abcd1234efgh"):
            self.assertNotIn("abcd1234efgh", jobs.clean(cmd), cmd)
        self.assertEqual(jobs.clean("python tools\\ghidra.py strings keyboard"), "python tools\\ghidra.py strings keyboard")


if __name__ == "__main__":
    unittest.main()
