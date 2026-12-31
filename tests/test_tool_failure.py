"""A file that is not there is a calm line with its name; every other failed tool call stays a red error."""
import io, json, sys, unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import orchestrator as o

NOT_FOUND = {"name": "FsError", "code": "FS_NOT_FOUND"}


class ToolFailure(unittest.TestCase):
    def line(self, result, error=NOT_FOUND, root="C:\\p\\game"):
        return o.tool_failure({"type": "tool_result", "status": "error", "result": result, "error": error}, root)

    def test_a_missing_file_is_named(self):
        self.assertEqual(self.line('Error: cannot read "C:\\p\\game\\work\\rea-overview.txt": not found'),
                         "ℹ filen findes ikke: work\\rea-overview.txt")

    def test_a_file_outside_the_project_keeps_its_whole_path(self):
        self.assertEqual(self.line('Error: cannot read "C:\\p\\game2\\a.txt": not found'), "ℹ filen findes ikke: C:\\p\\game2\\a.txt")

    def test_reading_past_the_end_does_not_say_the_file_is_missing(self):
        self.assertEqual(self.line('Error: offset 1450 is out of range for "C:\\p\\game\\a.py" (1381 lines)'),
                         "ℹ filen har kun 1381 linjer (workeren bad om linje 1450): a.py")

    def test_the_log_gets_the_name_without_the_project_folder(self):
        said = []
        with TemporaryDirectory() as d, mock.patch.object(o, "LOOP_STATE", SimpleNamespace(proj=Path(d))), mock.patch.object(o, "say", lambda *a: said.append(a[0])):
            ev = {"type": "tool_result", "status": "error", "error": NOT_FOUND, "result": f'Error: cannot read "{Path(d) / "work" / "a.txt"}": not found'}
            o.follow_events(io.StringIO(json.dumps(ev) + "\n"), Path(d) / "e.jsonl", {})
        self.assertEqual(said, [f"    ℹ filen findes ikke: {Path('work') / 'a.txt'}"])

    def test_everything_else_stays_an_error(self):
        self.assertTrue(self.line("Error: something new").startswith("✘ værktøj fejlede: "))
        self.assertTrue(self.line("denied", {"name": "FsError", "code": "FS_DENIED"}).startswith("✘ værktøj fejlede: "))
        self.assertEqual(o.tool_failure({"status": "error"}, "C:\\p"), "✘ værktøj fejlede: error")


if __name__ == "__main__":
    unittest.main()
