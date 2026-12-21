"""The cancellation control owns only the picker it launched."""
from pathlib import Path
import sys, subprocess, threading, unittest
from unittest.mock import patch, MagicMock
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dashboard

class Picker(unittest.TestCase):
    def child(self):
        proc=MagicMock()
        proc.__enter__.return_value=proc
        proc.returncode=0
        return proc

    def test_pre_cancel_does_not_spawn(self):
        stop=threading.Event()
        stop.set()
        with patch.object(dashboard.subprocess, "Popen", side_effect=AssertionError("Unexpected picker")):
            self.assertIsNone(dashboard.select_folder(stop))

    def test_cancel_during_wait_ends_this_child(self):
        stop=threading.Event()
        proc=self.child()
        proc.poll.return_value=None
        def communicate(**kwargs):
            if kwargs:
                stop.set()
                raise subprocess.TimeoutExpired('picker',.2)
            return b'',None
        proc.communicate.side_effect=communicate
        with patch.object(dashboard.subprocess,'Popen',return_value=proc):
            self.assertIsNone(dashboard.select_folder(stop))
        proc.kill.assert_called_once_with()

    def test_completed_picker_is_never_killed(self):
        for value,result in [(b'""',None),(b'"/Example Folder"',Path('/Example Folder'))]:
            proc=self.child()
            proc.poll.return_value=0
            proc.communicate.return_value=value,None
            with patch.object(dashboard.subprocess,'Popen',return_value=proc):
                self.assertEqual(dashboard.select_folder(threading.Event()),result)
            proc.kill.assert_not_called()

if __name__ == '__main__':
    unittest.main()
