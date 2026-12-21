"""Offline scheduled sender regression. No real scheduler, vault or relay changes here."""
from contextlib import contextmanager, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import conversation_hooks
import desktop_support
import github_sender as sender
import install_capture
import project_timer
import relay_sender as relay
from labpilot import localgit


def check(value, reason):
    if not value:
        raise AssertionError(reason)


def register(root):
    """Pin a fictional joined route in the temporary home, with no real pairing."""
    origin, alias, fingerprint = "https://monitor.invalid", "Fixture", "c"*64
    with sender.registry(create=True) as db:
        sender.register(db, alias, root)
        account = sender.sender_id(db)
        row = db.execute("SELECT * FROM projects").fetchone()
        db.executescript("""
            CREATE TABLE relay(id INTEGER PRIMARY KEY,origin TEXT,fingerprint TEXT,confirmed INTEGER);
            CREATE TABLE destination(id INTEGER PRIMARY KEY,pin TEXT);
            CREATE TABLE relay_schedule(workspace TEXT PRIMARY KEY,version INTEGER,last_pass INTEGER);
            CREATE TABLE timer_projects(workspace TEXT PRIMARY KEY,identity TEXT);
            CREATE TABLE desktop_job(id INTEGER PRIMARY KEY,alias TEXT,workspace TEXT);
        """)
        db.execute("INSERT INTO relay VALUES (1,?,?,1)", (origin, fingerprint))
        db.execute("INSERT INTO destination VALUES (1,?)", (relay.encode(relay.destination(origin, account)),))
        db.execute("INSERT INTO relay_schedule VALUES (?,1,0)", (row[3],))
        db.execute("INSERT INTO timer_projects VALUES (?,?)",
                   (row[3], relay.timer_identity(row, origin, account, fingerprint)))
        db.execute("INSERT INTO desktop_job VALUES (1,?,?)", (alias, row[3]))
    return origin, account, alias, row[3]


@contextmanager
def observe(git):
    calls = []
    if os.name == "nt":
        # Observe real CPython calls immediately before entering CreateProcess.
        # Never rewrite flags in the test harness or spawn a visible positive control.
        import _winapi
        original = _winapi.CreateProcess

        def observed(app, cmd, proc, thread, inherit, flags, *rest):
            check(app == git, "Expected the approved absolute Git executable")
            check(flags & subprocess.CREATE_NO_WINDOW, "Missing CREATE_NO_WINDOW")
            check(not flags & (subprocess.CREATE_NEW_CONSOLE | subprocess.DETACHED_PROCESS),
                  "Conflicting console flags")
            result = original(app, cmd, proc, thread, inherit, flags, *rest)
            calls.append(result[2])
            return result

        with patch.object(_winapi, "CreateProcess", observed):
            yield calls
    else:
        original = subprocess.Popen

        def observed(args, **kwargs):
            check(args[0] == git and "creationflags" not in kwargs, "Unexpected POSIX process options")
            result = original(args, **kwargs)
            calls.append(result.pid)
            return result

        with patch.object(subprocess, "Popen", observed):
            yield calls


def cycle():
    started = time.time()
    git = localgit.git_executable()
    check(git and Path(git).is_absolute(), "Git unavailable")
    with tempfile.TemporaryDirectory(prefix="pm-silent-") as tmp:
        home = Path(tmp).resolve()
        root = home / "Fictional Project"
        root.mkdir(mode=0o700)
        with patch.dict(os.environ, HOME=str(home), USERPROFILE=str(home)), observe(git) as calls:
            check(Path.home() == home, "A disposable login is required")
            command, env = desktop_support.git_command()
            subprocess.run([*command, "init", "--template=", "-q", "."], executable=git, cwd=root,
                           env=env, capture_output=True, check=True, timeout=10, **localgit.no_console())
            with redirect_stdout(io.StringIO()):
                install_capture.install(root, "Trial", True)
            check(relay.github_fingerprint(root) is None, "Unexpected origin")
            conversation_hooks.git_isolation(root, [], False, None)
            scope = register(root)
            origin, account, alias, workspace = scope
            events = []

            def request(site, action, token, data):
                check(site == origin, "Unexpected origin")
                events.append(action)
                if action == "settings":
                    return {"sender": account, "routes": [
                        dict(project=alias, workspace=workspace, version=1, enabled=1, detail=0, minutes=5)]}
                if action == "ack":
                    return {"version": data["version"]}
                raise AssertionError("Unexpected relay operation")

            with patch.object(relay, "keyring", return_value="b"*64), patch.object(relay, "request", request):
                before = len(calls)
                project_timer.tick(scope, require_desktop=True)
                during = len(calls)-before
            check(events == ["settings", "ack"], "Expected a full policy check and acknowledgment")
            with sender.registry() as db:
                check(db.execute("SELECT last_pass FROM relay_schedule").fetchone()[0] > 0,
                      "The due delivery pass did not finish")
            check(during >= 6, "Missing real Git calls in the timer")
            return dict(started=started, git_calls=len(calls), tick_git_calls=during,
                        silent_git_calls=len(calls) if os.name == "nt" else 0, tick_ok=True, ok=True)


class SilentTest(unittest.TestCase):
    def test_sender(self):
        self.assertTrue(cycle()["ok"])

    def test_flag_is_windows_only(self):
        if os.name == "nt":
            self.assertEqual(localgit.no_console(), {"creationflags": subprocess.CREATE_NO_WINDOW})
        else:
            self.assertEqual(localgit.no_console(), {})


if __name__ == "__main__":
    if os.name == "nt":
        from win32com.shell import shell, shellcon
        tempfile.tempdir = shell.SHGetFolderPath(0, shellcon.CSIDL_LOCAL_APPDATA, 0, 0)
    if len(sys.argv) == 3 and sys.argv[1] == "--cycle":
        output = Path(sys.argv[2])
        check(output.is_absolute() and output.is_dir(), "Missing trial receipt directory")
        # The audit hook is process-wide, so install it only in this standalone probe.
        sys.addaudithook(localgit.offline_only)
        result = cycle()
        with (output / (uuid.uuid4().hex + ".json")).open("x", encoding="utf-8") as stream:
            json.dump(result, stream)
    else:
        unittest.main()
