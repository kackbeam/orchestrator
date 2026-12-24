"""A PAUSE file that cannot be deleted, or that is taken away again, never ends a run with an error."""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import orchestrator as o  # noqa: E402


class PauseFileTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.st = SimpleNamespace(dir=Path(d.name), save=mock.Mock())
        self.pause = self.st.dir / "PAUSE"
        self.say = mock.Mock()
        for name, val in (("say", self.say), ("notify", mock.Mock()), ("check_stop_time", lambda st: False)):
            p = mock.patch.object(o, name, val)
            p.start()
            self.addCleanup(p.stop)

    def test_a_pause_is_used_up(self):
        self.pause.write_text("")
        self.assertTrue(o.check_pause(self.st))
        self.assertFalse(self.pause.exists())
        self.assertFalse(o.check_pause(self.st))

    def test_a_pause_that_was_cancelled_in_the_same_moment(self):
        with mock.patch.object(o, "pause_files", return_value=[self.pause]):   # seen, but gone before it is deleted
            self.assertFalse(o.check_pause(self.st))
        self.st.save.assert_not_called()

    def test_a_file_that_cannot_be_deleted_still_pauses(self):
        self.pause.write_text("")
        with mock.patch.object(Path, "unlink", side_effect=PermissionError):
            self.assertTrue(o.check_pause(self.st))
        self.st.save.assert_called_once()
        self.assertIn("⏸ Pause", self.say.call_args[0][0])   # the web page looks for this in the log
        self.assertIn("kunne ikke slettes", self.say.call_args[0][0])


if __name__ == "__main__":
    unittest.main()
