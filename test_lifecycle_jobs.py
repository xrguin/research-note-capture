"""Offline checks with disposable artifacts and mocked native managers."""
from pathlib import Path
import os
import plistlib
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lifecycle_jobs as lifecycle
import desktop_jobs as jobs
import project_timer as timer
import relay_sender as relay


class Detach(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE sender(id TEXT PRIMARY KEY);
            CREATE TABLE projects(alias TEXT PRIMARY KEY COLLATE NOCASE, root TEXT UNIQUE,
                label TEXT, origin TEXT UNIQUE, baseline TEXT, discussion INTEGER);
            CREATE TABLE relay(id INTEGER PRIMARY KEY,origin TEXT,fingerprint TEXT,confirmed INTEGER);
            CREATE TABLE destination(id INTEGER PRIMARY KEY,pin TEXT);
            CREATE TABLE relay_schedule(workspace TEXT PRIMARY KEY,version INTEGER,last_pass INTEGER);
            CREATE TABLE timer_projects(workspace TEXT PRIMARY KEY, identity TEXT);
            CREATE TABLE desktop_job(id INTEGER PRIMARY KEY,alias TEXT,workspace TEXT);
        """)
        self.origin, self.account, self.fingerprint = "https://monitor.invalid", "a"*24, "c"*64
        self.first = ("Alpha", "/fictional/alpha", "Alpha", "1"*24, "{}", 1)
        self.second = ("Beta", "/fictional/beta", "Beta", "2"*24, "{}", 1)
        self.db.execute("INSERT INTO sender VALUES (?)", (self.account,))
        self.db.execute("INSERT INTO relay VALUES (1,?,?,1)", (self.origin, self.fingerprint))
        self.db.execute("INSERT INTO destination VALUES (1,?)",
                        (relay.encode(relay.destination(self.origin, self.account)),))
        for row in (self.first, self.second):
            self.db.execute("INSERT INTO projects VALUES (?,?,?,?,?,?)", row)
            self.db.execute("INSERT INTO relay_schedule VALUES (?,1,0)", (row[3],))
            self.db.execute("INSERT INTO timer_projects VALUES (?,?)",
                            (row[3], relay.timer_identity(row, self.origin, self.account, self.fingerprint)))
        self.db.execute("INSERT INTO desktop_job VALUES (1,?,?)", self.scope(self.first)[2:])
        self.db.commit()
        self.db.execute("BEGIN IMMEDIATE")
        platform = patch.object(timer, "PLATFORM", "darwin")
        platform.start()
        self.addCleanup(platform.stop)

    def scope(self, project):
        return (self.origin, self.account, project[0], project[3])

    def pin(self):
        return self.db.execute("SELECT alias,workspace FROM desktop_job").fetchall()

    @patch.object(lifecycle, "remove_native")
    def test_nonanchor_preserves_existing_sender(self, remove):
        lifecycle.detach(self.db, {self.second[1]})
        remove.assert_not_called()
        self.assertEqual(self.pin(), [self.scope(self.first)[2:]])

    @patch.object(lifecycle, "remove_native", return_value=True)
    @patch.object(jobs, "mac_job", return_value=False)
    def test_anchor_replaced_and_reused(self, mac, remove):
        lifecycle.detach(self.db, {self.first[1]})
        remove.assert_called_once_with(self.scope(self.first))
        self.assertEqual(self.pin(), [self.scope(self.second)[2:]])
        self.assertEqual(mac.call_args.args[0][-4:], list(self.scope(self.second)))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM projects").fetchone(), (2,))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM timer_projects").fetchone(), (2,))
        # The caller may now remove its rows. Existing checks reuse the new route.
        self.db.execute("DELETE FROM timer_projects WHERE workspace=?", (self.first[3],))
        self.db.execute("DELETE FROM projects WHERE root=?", (self.first[1],))
        mac.return_value = True
        jobs.ensure(self.db, self.scope(self.second), timer.HERE / "project_timer.py", "darwin")
        self.assertEqual(self.pin(), [self.scope(self.second)[2:]])

    @patch.object(lifecycle, "remove_native", return_value=True)
    @patch.object(lifecycle, "install_native")
    def test_last_removal_retires_pin(self, install, remove):
        lifecycle.detach(self.db, {self.first[1], self.second[1]})
        remove.assert_called_once_with(self.scope(self.first))
        install.assert_not_called()
        self.assertFalse(relay.table_exists(self.db, "desktop_job"))

    @patch.object(lifecycle, "remove_native", return_value=False)
    @patch.object(lifecycle, "install_native")
    def test_inactive_job_stays_inactive(self, install, remove):
        lifecycle.detach(self.db, {self.first[1]})
        install.assert_not_called()
        self.assertFalse(relay.table_exists(self.db, "desktop_job"))

    @patch.object(lifecycle, "remove_native", side_effect=lifecycle.SenderRemovalError("Mismatch"))
    def test_mismatched_native_job_preserves_pin(self, remove):
        with self.assertRaises(lifecycle.SenderRemovalError):
            lifecycle.detach(self.db, {self.first[1]})
        self.assertEqual(self.pin(), [self.scope(self.first)[2:]])

    @patch.object(lifecycle, "remove_native")
    def test_protected_trial_never_inspected(self, remove):
        self.db.execute("CREATE TABLE desktop_basic_job(id INTEGER, identity TEXT)")
        with self.assertRaisesRegex(lifecycle.SenderRemovalError, "exclusive basic sender"):
            lifecycle.detach(self.db, {self.first[1]})
        remove.assert_not_called()

    def test_linux_anchor_discovered_from_exact_service(self):
        self.db.execute("DROP TABLE desktop_job")
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            service = folder / lifecycle.SERVICE
            service.touch(mode=0o600)
            service.write_text(lifecycle.linux_definition(self.scope(self.first))[lifecycle.SERVICE])
            with patch.object(timer, "PLATFORM", "linux"), \
                    patch.object(timer, "unit_folder", return_value=folder), \
                    patch.object(lifecycle, "remove_native", return_value=True) as remove, \
                    patch.object(lifecycle, "install_native") as install:
                lifecycle.detach(self.db, {self.second[1]})
                remove.assert_not_called()
                lifecycle.detach(self.db, {self.first[1]})
                remove.assert_called_once_with(self.scope(self.first))
                install.assert_called_once_with(self.db, self.scope(self.second))

    @patch.object(lifecycle, "remove_native", return_value=True)
    @patch.object(lifecycle, "install_native", side_effect=[RuntimeError("Mock failure"), None])
    def test_failed_reanchor_restores_old_job(self, install, remove):
        with self.assertRaisesRegex(lifecycle.SenderRemovalError, "Retry removal"):
            lifecycle.detach(self.db, {self.first[1]})
        self.assertEqual([call.args[0] for call in remove.call_args_list],
                         [self.scope(self.first), self.scope(self.second)])
        self.assertEqual([call.args[1] for call in install.call_args_list],
                         [self.scope(self.second), self.scope(self.first)])
        self.db.rollback()
        self.assertEqual(self.pin(), [self.scope(self.first)[2:]])


class MacRemoval(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name).resolve()
        self.path = self.directory / (jobs.MAC_LABEL + ".plist")
        self.domain = f"gui/{os.getuid()}"
        self.destination = self.domain + "/" + jobs.MAC_LABEL
        self.argv = ["/fictional/python", "-I", "-B", "/fictional/project_timer.py", "--tick",
                     "https://monitor.invalid", "account", "Alpha", "workspace"]
        self.data = plistlib.dumps(jobs.mac_definition(self.argv))
        self.path.touch(mode=0o600)
        self.path.write_bytes(self.data)
        paths = patch.object(jobs, "mac_paths", return_value=(self.directory, self.path, self.domain,
                                                            self.destination))
        paths.start()
        self.addCleanup(paths.stop)

    def missing(self):
        return subprocess.CompletedProcess([], 113, "", f'Bad request.\nCould not find service "{jobs.MAC_LABEL}" in domain for user gui: {os.getuid()}')

    def loaded(self, argv=None):
        argv = argv or self.argv
        output = [self.destination + " = {", f"\tpath = {self.path}",
                  f"\tprogram = {argv[0]}", "\targuments = {"]
        output += ["\t\t" + word for word in argv]
        output += ["\t}", "\trun interval = 300 seconds", "}"]
        return subprocess.CompletedProcess([], 0, "\n".join(output), "")

    @patch.object(jobs, "launchctl")
    def test_exact_mac_job_stopped_and_removed(self, control):
        control.side_effect = [self.loaded(), None, self.missing()]
        self.assertTrue(lifecycle.remove_mac(self.argv))
        self.assertFalse(self.path.exists())
        self.assertEqual(control.call_args_list[1].args, ("bootout", self.destination))

    @patch.object(jobs, "launchctl")
    def test_mac_loaded_wrong_anchor_preserved(self, control):
        control.return_value = self.loaded([*self.argv[:-1], "other"])
        with self.assertRaises(Exception):
            lifecycle.remove_mac(self.argv)
        self.assertEqual(self.path.read_bytes(), self.data)
        self.assertTrue(all(call.args[0] == "print" for call in control.call_args_list))

    @patch.object(jobs, "launchctl")
    def test_mac_unloaded_exact_job(self, control):
        control.return_value = self.missing()
        self.assertFalse(lifecycle.remove_mac(self.argv))
        self.assertFalse(self.path.exists())
        self.assertTrue(all(call.args[0] == "print" for call in control.call_args_list))


class LinuxRemoval(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        self.scope = ("https://monitor.invalid", "a"*24, "Alpha", "1"*24)
        self.files = lifecycle.linux_definition(self.scope)
        for name, definition in self.files.items():
            file = self.folder / name
            file.touch(mode=0o600)
            file.write_text(definition)
        self.wants = self.folder / "timers.target.wants"
        self.wants.mkdir(mode=0o700)
        self.link = self.wants / lifecycle.TIMER
        self.link.symlink_to(self.folder / lifecycle.TIMER)
        self.active = True
        self.loaded = True
        self.foreign = False
        self.other = self.folder / "unrelated.service"
        self.other.write_text("unrelated")
        setting = patch.object(timer, "unit_folder", return_value=self.folder)
        setting.start()
        self.addCleanup(setting.stop)

    def systemctl(self, action, *args):
        if action == "show":
            name = args[0]
            fragment = str(self.folder / name) if self.loaded else ""
            if self.foreign and name == lifecycle.SERVICE:
                fragment += ".other"
            active = "active" if name == lifecycle.TIMER and self.active else "inactive"
            return "\n".join([f"FragmentPath={fragment}", "DropInPaths=",
                              "LoadState=" + ("loaded" if self.loaded else "not-found"),
                              f"ActiveState={active}", "NeedDaemonReload=no", "Job="])
        if action == "stop":
            self.assertEqual(args, (lifecycle.TIMER, lifecycle.SERVICE))
            self.active = False
        elif action == "daemon-reload":
            self.loaded = False
        else:
            raise AssertionError(action)

    def test_linux_exact_job_removed_without_touching_other_units(self):
        with patch.object(timer, "systemctl", side_effect=self.systemctl):
            self.assertTrue(lifecycle.remove_linux(self.scope))
        self.assertFalse(self.link.exists())
        self.assertTrue(all(not (self.folder / name).exists() for name in self.files))
        self.assertEqual(self.other.read_text(), "unrelated")

    def test_linux_foreign_manager_fragment_refused(self):
        self.foreign = True
        with patch.object(timer, "systemctl", side_effect=self.systemctl) as control:
            with self.assertRaises(lifecycle.SenderRemovalError):
                lifecycle.remove_linux(self.scope)
        self.assertTrue(all(call.args[0] == "show" for call in control.call_args_list))
        self.assertTrue(self.link.is_symlink())
        self.assertTrue(all((self.folder / name).exists() for name in self.files))

    def test_linux_custom_unit_refused_before_systemctl(self):
        (self.folder / lifecycle.SERVICE).write_text("custom")
        with patch.object(timer, "systemctl") as control:
            with self.assertRaises(lifecycle.SenderRemovalError):
                lifecycle.remove_linux(self.scope)
        control.assert_not_called()


class WindowsRemoval(unittest.TestCase):
    def setUp(self):
        self.folder = Mock()
        self.task = Mock()
        self.task.Name = "Project Monitor - fictional"
        self.task.Xml = "<fictional task>"
        self.task.GetInstances.return_value.Count = 0
        self.folder.GetTasks.return_value = [self.task]
        manager = patch.object(lifecycle, "windows_tasks", return_value=(self.folder, self.task.Name))
        manager.start()
        self.addCleanup(manager.stop)

    @patch.object(jobs, "windows_job", return_value=True)
    def test_windows_exact_job_deleted(self, verify):
        self.folder.DeleteTask.side_effect = lambda *args: setattr(self.folder.GetTasks, "return_value", [])
        self.assertTrue(lifecycle.remove_windows(["fictional pythonw"]))
        verify.assert_called_with(["fictional pythonw"], check_only=True)
        self.folder.DeleteTask.assert_called_once_with(self.task.Name, 0)

    @patch.object(jobs, "windows_job", return_value=True)
    def test_windows_running_job_stopped_before_deletion(self, verify):
        self.task.GetInstances.return_value.Count = 1
        self.task.Stop.side_effect = lambda *args: setattr(self.task.GetInstances.return_value, "Count", 0)
        self.folder.DeleteTask.side_effect = lambda *args: setattr(self.folder.GetTasks, "return_value", [])
        self.assertTrue(lifecycle.remove_windows(["fictional pythonw"]))
        self.task.Stop.assert_called_once_with(0)
        self.folder.DeleteTask.assert_called_once_with(self.task.Name, 0)

    @patch.object(jobs, "windows_job", side_effect=RuntimeError("Mismatch"))
    def test_windows_mismatch_not_stopped_or_deleted(self, verify):
        with self.assertRaises(RuntimeError):
            lifecycle.remove_windows(["fictional pythonw"])
        self.task.Stop.assert_not_called()
        self.folder.DeleteTask.assert_not_called()


@unittest.skipUnless(sys.platform == "darwin", "only macOS moves files to iCloud")
class FilesInTheCloud(unittest.TestCase):
    """A test cannot send a file to iCloud. Another mark of a file stands for it, and a script stands for the reading."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.log = self.home / "log"
        with patch.object(Path, "home", return_value=self.home), relay.sender.registry(create=True) as db:
            for name in ("one", "two"):
                (self.home / name).mkdir()
                db.execute("INSERT INTO projects VALUES (?,?,?,?,'{}',0)", (name, str(self.home / name), name, name))

    def away(self, name):
        path = self.home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        os.chflags(path, stat.UF_NODUMP)

    def check(self, script, *lines):
        """One check of the timer in its own process, started without the right to such files, as launchd does it."""
        program = self.home / "read"
        program.write_text("#!/bin/sh\n" + script)
        program.chmod(0o700)
        code = ["import ctypes, sys",
                "macos = ctypes.CDLL(None)",
                "macos.setiopolicy_np(3, 0, 1)",
                f"sys.path.insert(0, {str(timer.HERE)!r})",
                "import project_timer as timer",
                "timer.exchange_statuses = timer.collect_figures = lambda: None",
                f"timer.FETCH = [{{'+dataless': '+nodump', '/bin/cat': {str(program)!r}}}.get(x, x) for x in timer.FETCH]",
                f"timer.tick = lambda *a, **k: open({str(self.log)!r}, 'a').write(f'sent {{macos.getiopolicy_np(3, 0)}}')",
                "sys.argv = ['project_timer.py', '--tick', 'a', 'b', 'c', 'd']",
                *lines, "timer.main()"]
        done = subprocess.run([sys.executable, "-I", "-B", "-c", "\n".join(code)], capture_output=True, text=True,
                              timeout=60, env=dict(os.environ, HOME=str(self.home)))
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return self.log.read_text().splitlines()

    def test_a_check_first_brings_back_what_it_reads_and_nothing_else(self):
        """Without it, a read fails with "Resource deadlock avoided" and nothing is sent."""
        needed = ["one/.project-monitor/.research-notes/entries.git/index", "one/.project-monitor/conversations.sqlite",
                  "one/.claude/settings.local.json", "one/research/goal.json", "one/.research/health/a/b.json",
                  "two/.codex/hooks.json", "two/.agents/hooks.json", "two/.research-goal.json"]
        for name in (*needed, "one/.git/objects/pack/large.pack", "one/data.csv", "two/.claude/launch.json"):
            self.away(name)
        (self.home / "two/.project-monitor").mkdir()
        (self.home / "two/.project-monitor/here").touch()
        policy = f"{sys.executable} -I -S -c 'import ctypes; print(ctypes.CDLL(None).getiopolicy_np(3, 0))'"
        *read, last = self.check(f"""for f; do echo "$({policy}) $f" >> {self.log}; done""")
        self.assertEqual(sorted(read), sorted(f"2 {self.home / name}" for name in needed))
        self.assertEqual(last, "sent 1")

    def test_a_file_that_does_not_come_holds_up_no_other_folder(self):
        self.away("one/.project-monitor/file")
        self.assertEqual(timer.FETCH_SECONDS, 60)
        begin = time.monotonic()
        self.assertEqual(self.check("exec sleep 9", "timer.FETCH_SECONDS = .2"), ["sent 1"])
        self.assertLess(time.monotonic() - begin, 9)

    def test_a_check_that_cannot_start_a_program_goes_on_without_the_right(self):
        self.assertEqual(self.check("exit 1", "timer.subprocess.Popen = None"), ["sent 1"])

    def test_a_check_without_a_registry_goes_on(self):
        (self.home / ".project-monitor-sender/registry.sqlite").unlink()
        self.assertEqual(self.check("exit 1"), ["sent 1"])


if __name__ == "__main__":
    unittest.main()
