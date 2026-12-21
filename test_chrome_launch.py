"""Synthetic Chrome discovery and launch checks. Never open a real browser."""
import os
from pathlib import Path, PureWindowsPath
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import chrome_launch as chrome


TOKEN = "A" * 43
URL = "http://127.0.0.1:49152/#" + TOKEN


class ChromeDiscovery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def fake_executable(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"Fictional test file only")
        path.chmod(0o700)
        return path

    def test_mac_prefers_system_then_user_applications(self):
        with patch.object(Path, "home", return_value=self.root):
            system, user = chrome._candidate_paths("mac")
        bundle = "Google Chrome.app/Contents/MacOS/Google Chrome"
        self.assertEqual(system, Path("/Applications") / bundle)
        self.assertEqual(user, self.root / "Applications" / bundle)
        first = self.root / "System Applications" / bundle
        second = self.fake_executable(user)
        with patch.object(chrome, "_candidate_paths", return_value=(first, second)):
            self.assertEqual(chrome.chrome_executable("mac"), second)
            self.fake_executable(first)
            self.assertEqual(chrome.chrome_executable("mac"), first)

    def test_windows_uses_native_known_folders_in_order(self):
        bases = [PureWindowsPath(name) for name in (r"C:\Program Files", r"C:\Program Files (x86)",
                                                   r"C:\Users\Fictional\AppData\Local")]
        module = types.ModuleType("win32com.shell")
        module.shell = types.SimpleNamespace(SHGetFolderPath=Mock(side_effect=[str(path) for path in bases]))
        module.shellcon = types.SimpleNamespace(CSIDL_PROGRAM_FILES=1, CSIDL_PROGRAM_FILESX86=2,
                                               CSIDL_LOCAL_APPDATA=3)
        package = types.ModuleType("win32com")
        package.__path__ = []
        with patch.dict(sys.modules, {"win32com": package, "win32com.shell": module}), \
                patch.dict(os.environ, {"ProgramFiles": "untrusted", "LOCALAPPDATA": "untrusted"}), \
                patch.object(chrome, "Path", PureWindowsPath):
            candidates = chrome._candidate_paths("windows")
        module.shell.SHGetFolderPath.assert_has_calls([call(0, flag, 0, 0) for flag in (1, 2, 3)])
        self.assertEqual(candidates, tuple(base / "Google/Chrome/Application/chrome.exe" for base in bases))
        candidates = tuple(self.root / name / "Google/Chrome/Application/chrome.exe"
                           for name in ("Program Files", "Program Files (x86)", "Local AppData"))
        local = self.fake_executable(candidates[2])
        with patch.object(chrome, "_candidate_paths", return_value=candidates):
            self.assertEqual(chrome.chrome_executable("windows"), local)
            x86 = self.fake_executable(candidates[1])
            self.assertEqual(chrome.chrome_executable("windows"), x86)
            first = self.fake_executable(candidates[0])
            self.assertEqual(chrome.chrome_executable("windows"), first)

    def test_windows_skips_unavailable_or_nonlocal_known_folders(self):
        module = types.ModuleType("win32com.shell")
        module.shell = types.SimpleNamespace(SHGetFolderPath=Mock(side_effect=[
            OSError("Absent"), r"/\fictional-server\share", r"C:\Users\Fictional\AppData\Local"]))
        module.shellcon = types.SimpleNamespace(CSIDL_PROGRAM_FILES=1, CSIDL_PROGRAM_FILESX86=2,
                                               CSIDL_LOCAL_APPDATA=3)
        package = types.ModuleType("win32com")
        package.__path__ = []
        with patch.dict(sys.modules, {"win32com": package, "win32com.shell": module}), \
                patch.object(chrome, "Path", PureWindowsPath):
            self.assertEqual(chrome._candidate_paths("windows"),
                             (PureWindowsPath(r"C:\Users\Fictional\AppData\Local\Google\Chrome\Application\chrome.exe"),))

    def test_ubuntu_uses_fixed_stable_locations(self):
        self.assertEqual(chrome._candidate_paths("ubuntu"),
                         (Path("/opt/google/chrome/google-chrome"), Path("/usr/bin/google-chrome-stable"),
                          Path("/usr/bin/google-chrome")))
        stable = self.fake_executable(self.root / "opt/google/chrome/google-chrome")
        with patch.object(chrome, "_candidate_paths", return_value=(stable,)):
            self.assertEqual(chrome.chrome_executable("ubuntu"), stable)

    @unittest.skipIf(os.name == "nt", "Synthetic symlinks do not need Windows administrator permissions")
    def test_only_ubuntu_official_alias_target_is_accepted(self):
        stable = self.fake_executable(self.root / "opt/google/chrome/google-chrome")
        alias = self.root / "google-chrome-stable"
        alternative = self.root / "alternatives-google-chrome"
        alternative.symlink_to(stable)
        alias.symlink_to(alternative)
        with patch.object(chrome, "_LINUX_STABLE_PATH", stable), \
                patch.object(chrome, "_candidate_paths", return_value=(alias,)):
            self.assertEqual(chrome.chrome_executable("ubuntu"), stable)
            for system in ("mac", "windows"):
                with self.assertRaises(chrome.ChromeLaunchError):
                    chrome.chrome_executable(system)
            alias.unlink()
            alias.symlink_to(self.fake_executable(self.root / "unexpected"))
            with self.assertRaises(chrome.ChromeLaunchError):
                chrome.chrome_executable("ubuntu")

    def test_missing_directory_or_nonexecutable_is_rejected(self):
        empty = self.root / "missing"
        folder = self.root / "directory"
        folder.mkdir()
        file = self.fake_executable(self.root / "nonexecutable")
        with patch.object(chrome, "_candidate_paths", return_value=(empty, folder, file)), \
                patch.object(chrome.os, "access", return_value=False):
            for system in ("mac", "windows", "ubuntu"):
                with self.subTest(system=system), self.assertRaisesRegex(chrome.ChromeLaunchError, "Google Chrome stable"):
                    chrome.chrome_executable(system)
        with self.assertRaisesRegex(chrome.ChromeLaunchError, "Unsupported"):
            chrome.chrome_executable("unsupported")


class ChromeOpening(unittest.TestCase):
    def test_absolute_argv_preserves_spaces_on_every_platform(self):
        executable = Path(__file__).resolve().parent / "Fictional Program Files/Google Chrome"
        with patch.object(chrome, "chrome_executable", return_value=executable) as discover, \
                patch.object(chrome.subprocess, "Popen") as popen, \
                patch.object(chrome.subprocess, "CREATE_NEW_PROCESS_GROUP", 512, create=True):
            for system in ("mac", "windows", "ubuntu"):
                with self.subTest(system=system):
                    popen.reset_mock()
                    popen.return_value.poll.return_value = None
                    chrome.open_chrome(URL, system)
                    discover.assert_called_with(system)
                    options = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   shell=False, close_fds=True, cwd=str(executable.parent))
                    if system == "windows":
                        options["creationflags"] = 512
                    else:
                        options["start_new_session"] = True
                    popen.assert_called_once_with([str(executable), "--new-window", URL], **options)

    def test_unsafe_links_never_discover_or_launch(self):
        unsafe = [None, "", URL.replace("http:", "https:"), URL.replace("127.0.0.1", "localhost"),
                  URL.replace("127.0.0.1", "127.0.0.2"), URL.replace("127.0.0.1", "[::1]"),
                  URL.replace("49152", "65536"), URL.replace("49152", "0"), URL.replace("49152", "049152"),
                  URL.replace("49152", "-1"), URL.replace(":49152", ""), URL.replace("/#", "/path/#"),
                  URL.replace("/#", "/?q=1#"), URL.replace("/#", "#"), URL[:-1], URL + "A", URL + "\n",
                  URL[:-1] + "/", URL[:-1] + "=", URL[:-1] + "%", "file:///tmp/private", URL.replace("http://", "http://user@")]
        with patch.object(chrome, "chrome_executable") as discover, patch.object(chrome.subprocess, "Popen") as popen:
            for url in unsafe:
                with self.subTest(length=len(url) if isinstance(url, str) else None):
                    with self.assertRaisesRegex(chrome.ChromeLaunchError, "Invalid local"):
                        chrome.open_chrome(url, "mac")
            discover.assert_not_called()
            popen.assert_not_called()

    def test_missing_chrome_and_launch_failures_stop_without_echoing_address(self):
        with patch.object(chrome, "chrome_executable", side_effect=chrome.ChromeLaunchError("Google Chrome unavailable")), \
                patch.object(chrome.subprocess, "Popen") as popen:
            with self.assertRaisesRegex(chrome.ChromeLaunchError, "unavailable"):
                chrome.open_chrome(URL, "mac")
            popen.assert_not_called()
        with patch.object(chrome, "chrome_executable", return_value=Path("/fictional/Google Chrome")), \
                patch.object(chrome.subprocess, "Popen", side_effect=OSError(URL)):
            with self.assertRaisesRegex(chrome.ChromeLaunchError, "Could not open") as exc:
                chrome.open_chrome(URL, "mac")
            self.assertNotIn(TOKEN, str(exc.exception))
        with patch.object(chrome, "chrome_executable", return_value=Path("/fictional/Google Chrome")), \
                patch.object(chrome.subprocess, "Popen") as popen:
            popen.return_value.poll.return_value = 7
            with self.assertRaisesRegex(chrome.ChromeLaunchError, "could not start"):
                chrome.open_chrome(URL, "ubuntu")
            popen.return_value.poll.return_value = 0
            chrome.open_chrome(URL, "ubuntu")  # A running Chrome may accept the URL through handoff.


if __name__ == "__main__":
    unittest.main()
