"""The handover to a task's next attempt, read from the log of the one before."""
import json, os, sys, unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import attempt_notes as a


def call(tool, **args):
    return {"type": "tool_call", "tool": tool, "input": args}


class Handover(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.logs = Path(self.tmp.name)
        self.task = {"id": "M1.T1", "attempts": 2, "runs": [{"t0": 1000}, {"t0": 2000}]}

    def log(self, n, *events, at=1500):
        f = self.logs / f"M1.T1-{n}.events.jsonl"
        f.write_text("ikke json\n" + "\n".join(json.dumps(e) for e in events), encoding="utf-8")
        os.utime(f, (at, at))

    def text(self, status=""):
        return a.handover(self.logs, self.task, "C:\\proj", status)

    def test_a_patch_names_its_files_in_the_text(self):
        patch = ("*** Begin Patch\n*** Update File: src/a.py\n@@\n-*** Add File: no.py\n+x\n*** Add File: C:\\proj\\new.py\n+y\n"
                 "*** Update File: old.py\n*** Move to: moved.py\n*** Delete File: gone.py\n*** End Patch")
        self.log(1, call("apply_patch", input=patch), call("edit", path="src/a.py"), call("apply_patch", input=None))
        self.assertIn("Det rettede i: src/a.py, new.py, old.py, moved.py, gone.py\n", self.text())

    def test_dsh_log(self):
        self.log(1, call("read", path="C:\\proj\\src\\b.py"), call("read", path="src/b.py"), call("read", path="src/a.py"),
                 call("edit", path="src/a.py"), call("pwsh", command="python   -m unittest"), call("pwsh", command="git diff"),
                 call("pwsh", command="python -m unittest"),
                 {"type": "final", "text": 'RESULTAT: {"summary": "Rettede a", "problems": "b mangler"}'})
        t = self.text(" M src/a.py\n?? ny fil.py")
        self.assertIn("Ucommittet i projektet lige nu: src/a.py, ny fil.py.", t)
        self.assertIn("Det rettede i: src/a.py\n", t)
        self.assertIn("Det læste også (mest brugte først): src/b.py\n", t)
        self.assertIn("    git diff\n    python -m unittest\n", t)          # the newest last, each once
        self.assertIn("Det skrev til sidst: Rettede a b mangler", t)
        self.assertIn("ingen ucommittede ændringer", self.text())

    def test_claude_log(self):
        self.log(1, {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Edit", "input": {"file_path": "C:/proj/x.py"}}, {"type": "text", "text": "Færdig"}]}})
        t = self.text()
        self.assertIn("Det rettede i: x.py", t)
        self.assertIn("Det skrev til sidst: Færdig", t)

    def test_no_attempt_before_or_one_from_before_a_restart(self):
        self.log(1, call("edit", path="x.py"), at=500)      # older than the previous attempt: another round
        self.assertEqual(self.text(), "")
        self.task["runs"] = [{"t0": 2000}]
        self.log(1, call("edit", path="x.py"))
        self.assertEqual(self.text(), "")

    def test_an_attempt_that_was_cut_off_has_the_same_number(self):
        self.log(1, call("edit", path="gammel.py"))
        self.log(2, call("edit", path="ny.py"))
        self.assertIn("ny.py", self.text())

    def test_never_long(self):
        self.log(1, *[call("pwsh", command=f"{i} " + "x" * 900) for i in range(50)], *[call("read", path="d/" * 90 + f"{i}.py") for i in range(50)],
                 {"type": "final", "text": "ord " * 5000})
        self.assertLessEqual(len(self.text("\n".join(f" M {'m' * 90}{i}" for i in range(90)))), a.MAX_CHARS)


if __name__ == "__main__":
    unittest.main()
