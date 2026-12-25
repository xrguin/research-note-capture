"""A Setup or a window that ends badly, and the guards of the swap. Fictional logins, no network."""
import contextlib
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import cleanup_assets as assets
import dashboard
import github_sender as sender
import gui_actions as gui
import lifecycle_install as install
import setup_release as release
import test_release
import test_service
import test_upgrade_24

# Setup as the prompt starts it, stopped where it waits for the window.
WAITING = r'''
import sys, time
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
import setup_release as release
def wait(*args, **kwargs):
    with release.release_lock():
        print("held", flush=True)
        time.sleep(30)
with patch.object(release, "apply_release", wait), patch.object(release.setup, "console_python"), \
        patch.object(release.setup, "native_platform", return_value="mac"):
    raise SystemExit(release.main(["0" * 40]))
'''


class Release(unittest.TestCase):
    """The fictional login of test_release."""
    setUp = test_release.ReleaseTests.setUp
    ready = test_release.ReleaseTests.ready
    run_setup = test_release.ReleaseTests.run_setup

    def waiting_setup(self):
        child = subprocess.Popen([sys.executable, "-I", "-B", "-c", WAITING, str(HERE)],
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=dict(os.environ))
        self.addCleanup(child.stdout.close)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        self.assertEqual(child.stdout.readline().strip(), b"held")
        return child

    def end(self, child):
        child.kill()
        child.wait()
        until = time.monotonic() + 5    # in an environment of Windows the program ends a moment after its launcher
        while install.setup_running() and time.monotonic() < until:
            time.sleep(.05)

    @unittest.skipIf(os.name == "nt", "Windows ends a process without a signal")
    def test_a_closed_terminal_or_a_time_limit_frees_the_marker(self):
        for name in ("SIGTERM", "SIGHUP"):
            with self.subTest(signal=name):
                child = self.waiting_setup()
                child.send_signal(getattr(signal, name))
                self.assertEqual(child.wait(10), 1)
                self.assertFalse((assets.gui()/".upgrading").exists())

    def test_a_marker_counts_only_while_its_setup_lives(self):
        child = self.waiting_setup()
        marker = assets.gui()/".upgrading"
        (marker/("a"*48)).write_bytes(b"left over")
        self.assertTrue(install.setup_running())
        with self.assertRaisesRegex(setup_error(), "PM-BUSY"):
            self.run_setup()
        self.end(child)
        self.assertTrue(marker.is_dir())
        self.assertFalse(install.setup_running())
        (marker/("a"*48)).unlink()
        (marker/("b"*48)).write_bytes(b"left over")
        self.assertEqual(self.run_setup(), 0)
        self.assertFalse(marker.exists())

    def test_a_marker_of_23_or_with_other_files_stays(self):
        marker = assets.gui()/".upgrading"
        marker.parent.mkdir(mode=0o700)
        marker.mkdir(mode=0o700)
        self.assertTrue(install.setup_running())
        with self.assertRaisesRegex(setup_error(), "PM-BUSY"):
            self.run_setup()
        (marker/"owner").write_bytes(b"")
        (marker/"mine.txt").write_bytes(b"not ours")
        with self.assertRaisesRegex(setup_error(), "PM-BUSY"):
            self.run_setup()
        self.assertEqual((marker/"mine.txt").read_bytes(), b"not ours")

    @unittest.skipIf(os.name == "nt", "Windows gives up the lock before it deletes the file, after the installation")
    def test_of_two_setups_over_a_left_marker_only_one_goes_on(self):
        child = self.waiting_setup()
        self.end(child)
        clear, seen = install.clear_marker, []

        def second(lock):
            if not seen:
                seen.append("out")
                with contextlib.suppress(setup_error()), release.release_lock():
                    seen[0] = "in"
            clear(lock)
        with patch.object(install, "clear_marker", second), release.release_lock():
            pass
        self.assertEqual(seen, ["out"])

    def test_a_marker_whose_owner_another_holds_stays(self):
        with patch.object(install, "try_lock", return_value=None), \
                self.assertRaisesRegex(setup_error(), "PM-BUSY"), release.release_lock():
            pass
        self.assertTrue((assets.gui()/".upgrading").is_dir())

    def test_the_window_removes_only_a_marker_that_does_not_count(self):
        child = self.waiting_setup()
        marker = assets.gui()/".upgrading"
        install.remove_stale_marker()
        self.assertTrue((marker/"owner").is_file())
        self.end(child)
        (marker/"mine.txt").write_bytes(b"not ours")
        install.remove_stale_marker()
        self.assertTrue((marker/"owner").is_file())
        (marker/"mine.txt").unlink()
        (marker/("a"*48)).write_bytes(b"left over")
        install.remove_stale_marker()
        self.assertFalse(marker.exists())

    def test_only_the_new_instance_as_content_is_a_ready_signal(self):
        def wrong(runtime, python, system, *, probe):
            (runtime.parent/".upgrading"/probe).write_bytes(b"0"*32)
        self.probe.side_effect = wrong
        with patch.object(release, "READY_TIMEOUT", 0), self.assertRaisesRegex(setup_error(), "PM-WINDOW"):
            self.run_setup()


def setup_error():
    return release.setup.SetupError


class Swap(unittest.TestCase):
    """An installed 23, as in test_upgrade_24."""
    setUp = test_upgrade_24.UpgradeTo24.setUp
    login = test_upgrade_24.UpgradeTo24.login

    def files(self, runtime):
        return {p: p.read_bytes() for p in runtime.rglob("*") if p.is_file()}

    def unchanged_after(self, runtime, error, expected):
        before = self.files(runtime)
        with self.assertRaisesRegex(error, expected):
            install.install(HERE, self.python)
        self.assertEqual(self.files(runtime), before)

    def test_a_leftover_of_an_interrupted_swap_stops_setup(self):
        _, runtime, _ = self.login("de3dc1b")
        (runtime.parent/".installing").mkdir(mode=0o700)
        self.unchanged_after(runtime, release.setup.SetupError, "interrupted")

    def test_a_failed_rename_restores_the_installed_version(self):
        _, runtime, _ = self.login("de3dc1b")
        rename = Path.rename

        def move(path, dest):
            if path == runtime.parent/".installing/new":
                raise OSError("Synthetic failure between the two renames")
            return rename(path, dest)
        with patch.object(Path, "rename", move):
            self.unchanged_after(runtime, OSError, "between the two")
        self.assertFalse((runtime.parent/".installing").exists())

    def test_the_swap_checks_the_shortcut_again(self):
        _, runtime, receipt = self.login("de3dc1b")
        app = install.launcher_path(self.system)
        target = app/"Contents/MacOS/launcher" if self.system == "mac" else app
        if self.system == "windows":
            self.skipTest("A shortcut is checked natively on the hosted runner")
        target.write_bytes(target.read_bytes() + b"\n# changed\n")
        previous = install._read_manifest(runtime, install.V23_FILES)
        before = self.files(runtime)
        with self.assertRaises(release.setup.SetupError):
            install._swap_verified(runtime.parent/"none", runtime, previous, runtime.parent/"backup")
        self.assertEqual(self.files(runtime), before)

    def test_the_swap_holds_the_sender_list_and_the_folder_list(self):
        self.login("de3dc1b")
        databases = []
        for context in (sender.registry(create=True), gui.index(create=True)):
            with context as db:
                databases.append(db.execute("PRAGMA database_list").fetchone()[2])
        swap = install._swap_verified
        held = []

        def locked(*args):
            for path in databases:
                with contextlib.closing(sqlite3.connect(path, timeout=0)) as other:
                    try:
                        other.execute("BEGIN IMMEDIATE")
                    except sqlite3.OperationalError:
                        held.append(path)
            return swap(*args)
        with patch.object(install, "_swap_verified", locked):
            install.install(HERE, self.python)
        self.assertEqual(held, databases)

    def test_every_accepted_version_is_a_known_checkout(self):
        for revision in install.PREVIOUS.values():
            self.assertTrue(any(known.startswith(revision) for known in assets.KNOWN), revision)


class Window(test_service.Base):
    def test_a_marker_without_a_living_setup_does_not_stop_changes(self):
        self.session.instance = test_service.A
        runtime = self.home/"runtime"
        runtime.mkdir()
        (runtime/install.RECEIPT).write_text(json.dumps({"instance": test_service.A}))
        with patch.object(install, "location", return_value=runtime):
            key = self.key()
            (runtime.parent/".upgrading").mkdir()
            (runtime.parent/".upgrading/owner").write_bytes(b"")
            self.assertEqual(self.done(dict(action="send_now", key=key, confirmed=True))["state"], "done")

    def serve(self, **start):
        """dashboard.serve with no window: the folder that the service would watch."""
        watched = []

        class Service:
            asked = True

            def __init__(self, session, child, folder):
                watched.append(folder)
                session.removed = start.get("removed", False)

            def run(self, hello):
                pass
        with patch.object(dashboard, "Service", Service), patch.object(dashboard.subprocess, "Popen"), \
                patch.object(dashboard, "Session") as session, \
                patch.object(dashboard, "forget_cache") as forget, \
                patch.object(install, "remove_stale_marker") as self.cleared, \
                patch.object(dashboard, "one_window", **start.get("window", {"return_value": (True, None)})):
            session.return_value.removed = False
            session.return_value.setup_probe = ""
            self.assertTrue(dashboard.serve(self.api, command=(["window"], False)))
        return watched, forget

    def test_an_uninstall_from_a_window_without_the_lock_empties_the_cache(self):
        _, forget = self.serve(removed=True)
        forget.assert_called_once_with(dashboard.cache_folder())

    def test_the_window_removes_a_left_marker_at_its_start(self):
        self.serve()
        self.cleared.assert_called_once_with()

    def test_a_cache_folder_that_cannot_be_written_still_opens_the_window(self):
        watched, _ = self.serve(window={"side_effect": PermissionError("Synthetic")})
        self.assertEqual(watched, [None])

    def test_setup_asks_again_when_a_waiting_start_took_its_marker(self):
        folder = dashboard.cache_folder()
        marker = folder/dashboard.QUIT
        seen = []

        def take(path):
            seen.append(marker.exists())
            if len(seen) == 2:
                marker.unlink()     # the other start came first and cleared the markers
            return None if len(seen) < 3 else "lock"
        with patch.object(dashboard, "try_lock", take):
            self.assertEqual(dashboard.one_window(folder, "fictional-probe"), (True, "lock"))
        self.assertEqual(seen, [False, True, True])

    def test_setup_starts_beside_a_busy_window(self):
        folder = dashboard.cache_folder()
        with patch.object(dashboard, "try_lock", return_value=None):
            self.assertEqual(dashboard.one_window(folder, "fictional-probe", patience=.2), (True, None))

    def test_a_start_behind_a_closing_window_says_so_and_leaves_no_marker(self):
        folder = dashboard.cache_folder()
        with patch.object(dashboard, "try_lock", return_value=None), \
                self.assertRaisesRegex(dashboard.Problem, "still finishing"):
            dashboard.one_window(folder, "", patience=.2)
        self.assertFalse((folder/dashboard.RAISE).exists())


if __name__ == "__main__":
    unittest.main()
