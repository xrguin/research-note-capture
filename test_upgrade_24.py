"""Every earlier release upgrades to version 24. Fictional logins; the releases come from Git history."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import cleanup_assets as assets
import gui_actions as gui
import lifecycle_install as install
import setup_desktop as setup

RELEASES = tuple(install.PREVIOUS.values())


def release_files(revision):
    """The runtime files of one published release, and no others."""
    raw = subprocess.run(["git", "-c", "safe.directory=*", "-C", str(HERE), "archive", "--format=zip", revision],
                         capture_output=True, check=True, timeout=60).stdout
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        names = set(archive.namelist())
        listed = dict.fromkeys(install.V23_FILES + install.FILES)
        return {name: archive.read(name) for name in listed if name in names}


class UpgradeTo24(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.python = Path(sys.executable)
        self.system = setup.native_platform()

    def login(self, revision):
        """A login with one installed release, its shortcut and a selected folder."""
        home = self.base/("login-"+revision)
        desk = home/"Desktop"
        home.mkdir(mode=0o700)
        desk.mkdir(mode=0o700)
        context = contextlib.ExitStack()
        self.addCleanup(context.close)
        context.enter_context(patch.object(Path, "home", return_value=home))
        context.enter_context(patch.dict(os.environ, HOME=str(home), USERPROFILE=str(home),
                                         XDG_DATA_HOME=str(home/".local/share")))
        context.enter_context(patch.object(setup, "windows_desktop", return_value=desk))
        runtime = install.location()
        for folder in (runtime.parent, runtime, runtime/"labpilot"):
            folder.mkdir(mode=0o700)
        files = release_files(revision)
        for name, data in files.items():
            setup.write_exclusive(runtime/name, data)
        receipt = dict(instance="0"*32, python=str(self.python),
                       files={name: install.digest(runtime/name) for name in files})
        setup.write_exclusive(runtime/install.RECEIPT, json.dumps(receipt, sort_keys=True).encode())
        spec = importlib.util.spec_from_file_location("earlier_setup", runtime/"setup_desktop.py")
        earlier = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(earlier)
        with patch.object(earlier, "windows_desktop", return_value=desk, create=True):
            earlier.install_launcher(runtime, self.python, self.system, home)      # its own shortcut, without an icon
        with gui.index(create=True) as db:
            db.execute("INSERT INTO selected VALUES (?,'Fictional','[1, 2]')", (str(Path(HERE.anchor)/"fictional/folder"),))
        return home, runtime, receipt

    def outside_runtime(self, home):
        """Everything of the login that an upgrade must leave byte for byte: all but the app and its old copy."""
        return {str(path.relative_to(home)): path.read_bytes() for path in home.rglob("*")
                if path.is_file() and not path.is_relative_to(install.location())
                and "rollback-" not in str(path)}

    def has_icon(self):
        """Whether the shortcut names an icon file that is there."""
        app = install.launcher_path(self.system)
        if self.system == "mac":
            name = plistlib.loads((app/"Contents/Info.plist").read_bytes()).get("CFBundleIconFile")
            return bool(name) and (app/"Contents/Resources"/(name+".icns")).is_file()
        if self.system == "windows":
            import win32com.client
            name = win32com.client.Dispatch("WScript.Shell").CreateShortcut(str(app)).IconLocation.rsplit(",", 1)[0]
        else:
            name = next((line[5:] for line in app.read_text().splitlines() if line.startswith("Icon=")), "")
        return bool(name) and Path(name).is_file()

    def test_every_release_that_24_accepts(self):
        self.assertLessEqual({"de3dc1b", "d310a45", "ace2d53", "41293d7", "4c55ae3"}, set(RELEASES))
        for revision in RELEASES:
            with self.subTest(revision=revision):
                home, runtime, _ = self.login(revision)
                before = self.outside_runtime(home)
                self.assertEqual(install.inspect_install(HERE, self.python)[0], "Verified upgrade from "+revision)
                install.install(HERE, self.python)
                self.assertEqual(set(install.manifest(runtime)["files"]), set(install.FILES))
                self.assertIsNotNone(install.verify(runtime))
                self.assertEqual(self.outside_runtime(home), before)
                self.assertEqual(install.inspect_install(HERE, self.python)[0], "Already current")
                self.assertEqual(self.has_icon(), revision in ("ace2d53", "41293d7", "4c55ae3"))
                setup.install_launcher(runtime, self.python, self.system, home)
                self.assertTrue(self.has_icon())
                self.assertIsNotNone(install.verify(runtime))
                self.assertEqual(install.inspect_install(HERE, self.python)[0], "Already current")

    def test_uninstall_and_cleanup_know_the_copy_of_23(self):
        home, runtime, _ = self.login("de3dc1b")
        install.install(HERE, self.python)
        backup, = runtime.parent.glob("rollback-*")
        self.assertTrue((backup/"previous/app.js").is_file())
        detail = assets.describe(assets.inventory())
        self.assertEqual((detail["backups"], detail["retained"]), (1, []))
        with patch.object(assets, "upgrade_idle", return_value=True):
            removed, retained = assets.prune_upgrades(HERE)
        self.assertEqual((removed, retained), ([backup.name], []))
        cwd = Path.cwd()
        try:
            install.uninstall(runtime)
        finally:
            os.chdir(cwd)
        self.assertFalse(runtime.exists() or install.launcher_path(self.system).exists())

    @unittest.skipIf(os.name == "nt", "the entry of Ubuntu")
    def test_uninstall_on_ubuntu_takes_what_a_cut_off_change_left(self):
        with patch.object(setup, "native_platform", return_value="ubuntu"):
            self.system = "ubuntu"
            home, runtime, _ = self.login("d310a45")
            install.install(HERE, self.python)
            with patch.object(setup.os, "replace", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                setup.install_launcher(runtime, self.python, "ubuntu", home)
            entry = install.launcher_path("ubuntu")
            self.assertEqual(len(list(entry.parent.iterdir())), 2)
            cwd = Path.cwd()
            try:
                install.uninstall(runtime)
            finally:
                os.chdir(cwd)
            self.assertEqual(list(entry.parent.iterdir()), [])

    @contextlib.contextmanager
    def held_by_windows(self, runtime, blocked=None):
        """The open app holds its folder. Optionally one file cannot move either."""
        rename = Path.rename

        def move(path, dest):
            if path == runtime:
                error = PermissionError("Synthetic held folder")
                error.winerror = 32
                raise error
            if path == blocked:
                raise PermissionError("Synthetic held file")
            return rename(path, dest)

        # The shortcut itself is verified natively on the hosted Windows runner.
        with patch.object(Path, "rename", move), patch.object(setup, "native_platform", return_value="windows"), \
                patch.object(setup, "console_python", return_value=self.python), \
                patch.object(install, "verify_launcher"):
            yield

    def test_windows_replaces_23_in_place_while_it_is_open(self):
        _, runtime, _ = self.login("de3dc1b")
        with self.held_by_windows(runtime):
            install.install(HERE, self.python)
        self.assertEqual(set(install.manifest(runtime)["files"]), set(install.FILES))
        backup, = runtime.parent.glob("rollback-*")
        self.assertTrue((backup/"previous/app.js").is_file())
        self.assertFalse((runtime/"app.js").exists())

    def test_windows_restores_23_when_the_replacement_is_interrupted(self):
        _, runtime, receipt = self.login("de3dc1b")
        before = {p: p.read_bytes() for p in runtime.rglob("*") if p.is_file()}
        # The last old file to move, after others have left and before any new one arrives.
        for blocked in (runtime/list(receipt["files"])[-1],
                        runtime.parent/".installing/new/window.py"):
            with self.subTest(blocked=blocked.name), self.held_by_windows(runtime, blocked):
                with self.assertRaisesRegex(setup.SetupError, "retry Setup"):
                    install.install(HERE, self.python)
                self.assertEqual({p: p.read_bytes() for p in runtime.rglob("*") if p.is_file()}, before)
                self.assertFalse((runtime.parent/".installing").exists())


if __name__ == "__main__":
    if sys.platform == "win32":
        # A test login inherits the temporary folder of the runner. Use its own.
        from win32com.shell import shell, shellcon
        tempfile.tempdir = shell.SHGetFolderPath(0, shellcon.CSIDL_LOCAL_APPDATA, 0, 0)
    unittest.main()
