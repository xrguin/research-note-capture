"""Synthetic setup tests; no real launcher, desktop, or dashboard is opened."""
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import shlex
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parent))
SPEC = importlib.util.spec_from_file_location("setup_desktop", Path(__file__).with_name("setup_desktop.py"))
setup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(setup)


class Launchers(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name).resolve()
        self.root = self.base / "Fictional source ' and $"
        self.python = self.root / "environment/bin/python"
        self.root.mkdir()
        self.desktop = self.base / "Synthetic Desktop"
        self.desktop.mkdir()

    def test_check_does_not_recreate_a_disappearing_launcher(self):
        for name, build in [("mac", setup.mac_launcher), ("ubuntu", setup.ubuntu_launcher)]:
            with self.subTest(system=name):
                with self.assertRaises((setup.SetupError, FileNotFoundError)):
                    build(self.root, self.python, self.desktop, verify_only=True)
                self.assertEqual(list(self.desktop.iterdir()),[])

    def test_minimum_git(self):
        with patch.object(setup.shutil, "which", return_value=str(self.python)), patch.object(setup.subprocess,"run") as run:
            run.return_value.stdout=b"git version 2.27.0"
            with self.assertRaises(setup.SetupError):
                setup.check_git(self.root)
            run.return_value.stdout=b"git version 2.47.1.windows.1"
            setup.check_git(self.root)

    def test_mac_idempotence_and_safe_arguments(self):
        app = setup.mac_launcher(self.root, self.python, self.desktop)
        info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
        self.assertEqual(info["CFBundleExecutable"], "launcher")
        launch = app / "Contents/MacOS/launcher"
        self.assertTrue(launch.stat().st_mode & 0o100)
        self.assertEqual(shlex.split(launch.read_text().splitlines()[2]),
                         ["exec", *setup.dashboard_command(self.root, self.python)])
        self.assertEqual(app, setup.mac_launcher(self.root, self.python, self.desktop))
        with self.assertRaises(setup.SetupError):
            setup.mac_launcher(self.root, self.base / "Different python", self.desktop)

    def earlier_app(self):
        """The app as the releases before the icon made it."""
        app = self.desktop / "Project Monitor.app"
        for name, (content, mode) in setup.mac_files(self.root, self.python, icon=False).items():
            (app / name).parent.mkdir(parents=True, exist_ok=True)
            setup.write_exclusive(app / name, content, mode)
        return app

    def contents(self, app):
        return {path.relative_to(app).as_posix(): path.read_bytes() for path in app.rglob("*") if path.is_file()}

    def test_mac_app_has_the_icon(self):
        app = setup.mac_launcher(self.root, self.python, self.desktop)
        self.assertEqual(plistlib.loads((app / "Contents/Info.plist").read_bytes())["CFBundleIconFile"], "icon")
        picture = (app / "Contents/Resources/icon.icns").read_bytes()
        self.assertEqual((picture[:4], int.from_bytes(picture[4:8], "big")), (b"icns", len(picture)))
        setup.remove_mac_app(app)
        self.assertEqual(list(self.desktop.iterdir()), [])

    def test_mac_app_of_an_earlier_release_gets_the_icon(self):
        whole = self.contents(setup.mac_launcher(self.root, self.python, self.desktop))
        setup.remove_mac_app(self.desktop / "Project Monitor.app")
        app = self.earlier_app()
        before = self.contents(app)
        self.assertNotIn("CFBundleIconFile", plistlib.loads(before["Contents/Info.plist"]))
        os.utime(app, (1, 1))
        self.assertEqual(setup.mac_launcher(self.root, self.python, self.desktop, verify_only=True), app)
        self.assertEqual((self.contents(app), app.stat().st_mtime), (before, 1))
        self.assertEqual(setup.mac_launcher(self.root, self.python, self.desktop), app)
        self.assertEqual(self.contents(app), whole)
        self.assertGreater(app.stat().st_mtime, 1)      # Finder keeps the old picture otherwise
        with self.assertRaises(setup.SetupError):
            setup.mac_launcher(self.root, self.base / "Different python", self.desktop)

    def test_mac_app_stays_valid_when_the_change_to_the_icon_is_cut_off(self):
        whole = self.contents(setup.mac_launcher(self.root, self.python, self.desktop))
        setup.remove_mac_app(self.desktop / "Project Monitor.app")
        write = setup.write_exclusive

        def half(number):
            calls = []

            def cut(path, data, mode=0o600):
                calls.append(path)
                if len(calls) == number:
                    write(path, data[:50], mode)
                    raise KeyboardInterrupt
                write(path, data, mode)
            return patch.object(setup, "write_exclusive", cut)
        for name, stop in (("folder", patch.object(setup, "write_exclusive", side_effect=KeyboardInterrupt)),
                           ("icon", half(1)), ("list", half(2)),
                           ("swap", patch.object(setup.os, "replace", side_effect=KeyboardInterrupt))):
            with self.subTest(after=name):
                app = self.earlier_app()
                with stop, self.assertRaises(KeyboardInterrupt):
                    setup.mac_launcher(self.root, self.python, self.desktop)
                self.assertEqual(setup.mac_launcher(self.root, self.python, self.desktop, verify_only=True), app)
                left = self.contents(app)
                setup.remove_mac_app(app)       # an uninstall in this state
                self.assertFalse(app.exists())
                self.earlier_app()
                for path, content in left.items():
                    (app / path).parent.mkdir(exist_ok=True)
                    (app / path).write_bytes(content)
                setup.mac_launcher(self.root, self.python, self.desktop)
                self.assertEqual(self.contents(app), whole)
                setup.remove_mac_app(app)

    def test_mac_app_that_cannot_be_changed_still_works(self):
        app = self.earlier_app()
        before = self.contents(app)["Contents/Info.plist"]
        with patch.object(setup.os, "replace", side_effect=PermissionError("Synthetic")):
            self.assertEqual(setup.mac_launcher(self.root, self.python, self.desktop), app)
        self.assertEqual((app / "Contents/Info.plist").read_bytes(), before)

    def test_a_picture_that_is_not_ours_is_refused_and_kept(self):
        app = self.earlier_app()
        for name in ("icon.icns", "Info.plist"):
            own = app / "Contents/Resources" / name
            own.parent.mkdir(exist_ok=True)
            own.write_bytes(b"Of the person")
            for verify_only in (True, False):
                with self.subTest(name, verify_only=verify_only), self.assertRaises(setup.SetupError):
                    setup.mac_launcher(self.root, self.python, self.desktop, verify_only=verify_only)
            self.assertEqual(own.read_bytes(), b"Of the person")
            own.unlink()
        self.assertEqual(setup.mac_launcher(self.root, self.python, self.desktop), app)

    def test_mac_existing_unrelated_app_survives(self):
        app = self.desktop / "Project Monitor.app"
        app.mkdir()
        evidence = app / "user file"
        evidence.write_text("Unrelated")
        with self.assertRaises(setup.SetupError):
            setup.mac_launcher(self.root, self.python, self.desktop)
        self.assertEqual(evidence.read_text(), "Unrelated")

    def test_ubuntu_idempotence_and_conflict(self):
        path = setup.ubuntu_launcher(self.root, self.python, self.desktop)
        self.assertIn("Terminal=false", path.read_text())
        self.assertIn("Exec=" + setup.desktop_exec(setup.dashboard_command(self.root, self.python)),
                      path.read_text())
        self.assertEqual(path, setup.ubuntu_launcher(self.root, self.python, self.desktop))
        # An entry of an earlier release is the same without the last two lines.
        whole = path.read_text()
        *earlier, picture, name = whole.splitlines(keepends=True)
        self.assertEqual((picture, name), (f"Icon={setup.desktop_value(str(self.root))}/icon.png\n",
                                           "StartupWMClass=project-monitor\n"))
        path.write_text("".join(earlier))
        setup.ubuntu_launcher(self.root, self.python, self.desktop, verify_only=True)
        self.assertEqual(path.read_text(), "".join(earlier))
        with patch.object(setup.os, "replace", side_effect=PermissionError("Synthetic")):
            self.assertEqual(setup.ubuntu_launcher(self.root, self.python, self.desktop), path)
        self.assertEqual(path.read_text(), "".join(earlier))
        setup.ubuntu_launcher(self.root, self.python, self.desktop)
        self.assertEqual((path.read_text(), list(self.desktop.iterdir())), (whole, [path]))
        path.write_text("Unrelated")
        with self.assertRaises(setup.SetupError):
            setup.ubuntu_launcher(self.root, self.python, self.desktop)
        self.assertEqual(path.read_text(), "Unrelated")

    @unittest.skipIf(sys.platform=="win32","POSIX symlink fixture")
    def test_ubuntu_rejects_redirected_parent_before_writing(self):
        alias = self.base / "other"
        alias.symlink_to(self.desktop,target_is_directory=True)
        with self.assertRaises(setup.SetupError):
            setup.ubuntu_launcher(self.root, self.python, alias)
        self.assertEqual(list(self.desktop.iterdir()),[])

    def test_ubuntu_unsupported_config_is_detected(self):
        with patch.dict("os.environ", {"XDG_CONFIG_HOME":str(self.base/"unrelated")}):
            with self.assertRaises(Exception):
                setup.check_ubuntu_paths()

    def test_ubuntu_existing_link_is_never_followed(self):
        path = self.desktop / "org.projectmonitor.desktop"
        target = self.base / "unrelated"
        target.write_text("Preserve me")
        path.symlink_to(target)
        with self.assertRaises(setup.SetupError):
            setup.ubuntu_launcher(self.root, self.python, self.desktop)
        self.assertEqual(target.read_text(), "Preserve me")

    def test_windows_shortcut_properties_and_conflicts(self):
        class Shortcut:
            def __init__(self, filename):
                self.filename = Path(filename)
                self.IconLocation, self.Hotkey = ",0", ""
                if self.filename.exists():
                    for key, value in json.loads(self.filename.read_text()).items():
                        setattr(self, key, value)

            def Save(self):
                fields = ("TargetPath", "Arguments", "WorkingDirectory", "Description", "IconLocation", "Hotkey")
                self.filename.write_text(json.dumps({name: getattr(self, name) for name in fields}))

        class Shell:
            CreateShortcut = Shortcut

        package = ModuleType("win32com")
        client = ModuleType("win32com.client")
        client.Dispatch = lambda name: Shell()
        package.client = client
        with patch.dict(sys.modules, {"win32com": package, "win32com.client": client}):
            python = self.root / "Python environment/python.exe"
            path = setup.windows_launcher(self.root, python, self.desktop)
            properties = json.loads(path.read_text())
            self.assertEqual(properties["TargetPath"], str(python.with_name("pythonw.exe")))
            self.assertIn("--open-dashboard", properties["Arguments"])
            self.assertEqual(properties["WorkingDirectory"], str(self.root))
            self.assertEqual(setup.windows_launcher(self.root, python, self.desktop), path)
            with self.assertRaises(setup.SetupError):
                setup.windows_launcher(self.root, self.root / "Other/python.exe", self.desktop)
            self.assertEqual(json.loads(path.read_text()), properties)
            self.assertEqual(properties["IconLocation"], str(self.root / "icon.ico") + ",0")
            # The shortcut of an earlier release has no icon. One that the person chose stays.
            # So does a key that the person gave to it. A refusal of Windows is a COM error, which is no OSError.
            properties["Hotkey"] = "CTRL+ALT+P"
            for icon, after in ((",0", properties["IconLocation"]), ("C:\\own.ico,2", "C:\\own.ico,2")):
                path.write_text(json.dumps(dict(properties, IconLocation=icon)))
                with patch.object(Shortcut, "Save", side_effect=RuntimeError("Synthetic COM error")):
                    self.assertEqual(setup.windows_launcher(self.root, python, self.desktop), path)
                setup.windows_launcher(self.root, python, self.desktop, verify_only=True)
                with patch.object(setup.os, "replace", side_effect=PermissionError("Synthetic")):
                    self.assertEqual(setup.windows_launcher(self.root, python, self.desktop), path)
                self.assertEqual(json.loads(path.read_text())["IconLocation"], icon)
                setup.windows_launcher(self.root, python, self.desktop)
                self.assertEqual(json.loads(path.read_text()), dict(properties, IconLocation=after))
                self.assertEqual(list(self.desktop.iterdir()), [path])

    def test_ubuntu_exec_escapes_special_characters(self):
        self.assertEqual(setup.desktop_exec(["/some/a % ` $\""]), r'"/some/a %% \\` \\$\\""')
        with self.assertRaises(setup.SetupError):
            setup.desktop_exec(["/some/b\nname"])

    def test_detached_uses_fixed_checkout_and_interpreter(self):
        with patch.object(setup.subprocess, "Popen") as spawn:
            setup.spawn_dashboard(self.root, self.python, "mac")
        command, = spawn.call_args.args
        settings = spawn.call_args.kwargs
        self.assertEqual(command, setup.dashboard_command(self.root, self.python))
        self.assertEqual(settings["cwd"], self.root)
        self.assertTrue(settings["start_new_session"])
        self.assertNotIn("shell", settings)

    def test_console_python_keeps_venv_path(self):
        self.python.parent.mkdir(parents=True)
        target = self.base / "real-python"
        target.touch()
        self.python.symlink_to(target)
        self.assertEqual(setup.console_python(str(self.python), "mac"), self.python)

    def test_checkout_validation(self):
        with self.assertRaises(setup.SetupError):
            setup.validate_checkout(self.root)
        (self.root / ".git").mkdir()
        for name in setup.REQUIRED_FILES:
            (self.root / name).touch()
        setup.validate_checkout(self.root)

    def test_setup_needs_no_chrome(self):
        with patch.dict(sys.modules, {"chrome_launch": None}), patch.object(setup, "check_git"), \
                patch.object(setup, "check_tk"):
            local, delivery = setup.prerequisites(self.root, Path(sys.executable), "mac")
        self.assertFalse([line for line in local + delivery if "Chrome" in line])

    def test_setup_names_the_python_of_the_window_on_macos_only(self):
        for old, more in ((False, []), (True, [setup.LOST_CLICKS])):
            answer = json.dumps(["/Fictional/python3.14", old]).encode()
            with patch.object(setup.subprocess, "run") as run:
                run.return_value.stdout = answer
                self.assertEqual(setup.window_report("mac"), ["Window: /Fictional/python3.14"] + more)
        with patch.object(setup.subprocess, "run", side_effect=AssertionError("Not asked elsewhere")):
            self.assertEqual(setup.window_report("windows") + setup.window_report("ubuntu"), [])

    @unittest.skipUnless(sys.platform == "darwin", "The choice of a Python is for macOS")
    def test_the_service_answers_which_python(self):
        line = setup.window_report("mac")[0]
        self.assertTrue(Path(line.removeprefix("Window: ")).is_file(), line)

    def test_local_dashboard_with_missing_delivery_dependencies(self):
        for check, result in [(True, 1), (False, 0)]:
            with (patch.object(Path, "home", return_value=self.base),
                  patch.object(setup, "native_platform", return_value="mac"),
                  patch("lifecycle_install.install",return_value=self.root),
                  patch.object(setup, "console_python", return_value=self.python),
                  patch.object(setup, "validate_checkout"),
                  patch.object(setup, "prerequisites", return_value=([], ["Toy delivery problem"])),
                  patch.object(setup, "install_launcher", return_value=self.desktop / "Launcher") as install,
                  patch.object(setup, "spawn_dashboard") as launch):
                self.assertEqual(setup.main(["--check"] if check else []), result)
                self.assertEqual(install.called, not check)
                self.assertEqual(launch.called, not check)

    def test_missing_local_dependency_prevents_launcher(self):
        with (patch.object(setup, "native_platform", return_value="mac"),
              patch.object(setup, "console_python", return_value=self.python),
              patch.object(setup, "validate_checkout"),
              patch.object(setup, "prerequisites", return_value=(["Toy local problem"], [])),
              patch.object(setup, "install_launcher") as install,
              patch.object(setup, "spawn_dashboard") as launch):
            self.assertEqual(setup.main([]), 1)
            install.assert_not_called()
            launch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
