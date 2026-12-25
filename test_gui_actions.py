"""GUI actions using fictional isolated projects and mock relay transport."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
import conversation_hooks as hooks
import folder_mode
import gui_actions as gui
import github_sender as sender
from install_capture import FOLDER, MANIFEST, hashes, replace_checked
import relay_sender as relay

ORIGIN = gui.ORIGIN


class GuiActions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="pm-gui-test-")
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name).resolve()
        self.env = patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home))
        self.env.start()
        self.addCleanup(self.env.stop)
        self.root = self.home / "fictional"
        self.make_git(self.root)

    def make_git(self, root):
        root.mkdir()
        cli, env = gui.desktop.git_command()
        subprocess.run([*cli, "init", "-q", "--template=", "--initial-branch=main", "."],
                       cwd=root, env=env, check=True)

    def add(self, clients="codex"):
        gui.perform("add", self.root, alias="Fictional", clients=clients)

    def test_add_status_pause_stop_and_no_registration(self):
        self.add("claude,codex")
        row, = gui.list_folders()
        self.assertEqual(row["clients"], "claude,codex")
        self.assertFalse(row["registered"])
        self.assertFalse(row["connected"])
        self.assertFalse(row["chats"])
        self.assertFalse((self.home / ".project-monitor-sender").exists())
        gui.perform("pause", self.root)
        self.assertTrue(gui.list_folders()[0]["paused"])
        gui.perform("resume", self.root)
        self.assertFalse(gui.list_folders()[0]["paused"])
        gui.perform("stop", self.root)
        self.assertEqual(gui.list_folders()[0]["clients"], "")
        gui.perform("forget", self.root)
        self.assertEqual(gui.list_folders(), [])
        self.assertTrue((self.root / sender.STATE).is_dir())

    def files(self):
        return {name: (self.root / name).read_bytes() for name in hooks.CONFIG.values() if (self.root / name).exists()}

    def test_every_choice_of_apps_and_the_change_between_them(self):
        self.assertEqual(hooks.CLIENTS, ("claude", "codex", "antigravity", "claude,codex", "claude,antigravity",
                                         "codex,antigravity", "claude,codex,antigravity"))
        self.add("claude,codex,antigravity")
        self.assertEqual(gui.list_folders()[0]["clients"], "claude,codex,antigravity")
        for clients in hooks.CLIENTS:
            with self.subTest(clients=clients):
                self.assertEqual(gui.perform("apps", self.root, clients=clients) and gui.list_folders()[0]["clients"], clients)
                ours = [client for client, name in hooks.CONFIG.items() if b"--receive-hook" in self.files().get(name, b"")]
                self.assertEqual(",".join(ours), clients)
                self.assertEqual((self.root / ".agents").exists(), "antigravity" in clients)
        before = self.files()
        for wrong in ("", "codex,claude", "claude,claude", "cursor", None):
            with self.assertRaisesRegex(gui.GuiError, "^Choose at least one app"):
                gui.perform("apps", self.root, clients=wrong)
        self.assertEqual(self.files(), before)

    def test_the_third_app_records_only_when_it_is_named(self):
        self.add("codex")
        gui.cli(self.root, "--hooks", "enable")
        self.assertEqual((gui.client_flags(self.root), (self.root / ".agents").exists()), ("claude,codex", False))
        gui.cli(self.root, "--hooks", "enable", "--hook-client", "antigravity")
        self.assertEqual(gui.client_flags(self.root), "claude,codex,antigravity")
        entry = json.loads(self.files()[hooks.CONFIG["antigravity"]])["project-monitor"]
        self.assertEqual(list(entry), ["PreInvocation", "Stop"])
        for (one,) in entry.values():
            # The way back to version 23 knows our command by this end.
            self.assertRegex(one["command"], r"install_capture\.py[\"']? --receive-hook antigravity [0-9a-f]{64}$")
        for wrong in ("codex,claude", "cursor", ""):
            with self.subTest(wrong=wrong), self.assertRaises(gui.GuiError):
                gui.cli(self.root, "--hooks", "disable", "--hook-client", wrong)
        gui.cli(self.root, "--hooks", "disable")
        self.assertEqual((gui.client_flags(self.root), (self.root / ".agents").exists()), ("", False))

    def test_a_file_that_git_tracks_is_refused_with_its_name(self):
        command, env = gui.desktop.git_command()
        for client, name in hooks.CONFIG.items():
            with self.subTest(client=client):
                root = self.home / client
                self.make_git(root)
                (root / name).parent.mkdir()
                (root / name).write_text("{}")
                subprocess.run([*command, "add", name], cwd=root, env=env, check=True)
                with self.assertRaisesRegex(gui.GuiError, ": Git tracks " + re.escape(name) + "$"):
                    gui.perform("add", root, alias="Fictional-" + client, clients=client)
                self.assertEqual((root / name).read_text(), "{}")

    def test_a_new_app_that_is_refused_changes_nothing(self):
        self.add("claude,codex")
        (self.root / ".agents").mkdir()
        (self.root / ".agents/hooks.json").write_text("// a comment\n{}")
        before = self.files()
        with self.assertRaises(gui.GuiError):
            gui.perform("apps", self.root, clients="claude,antigravity")
        self.assertEqual((self.files(), gui.client_flags(self.root)), (before, "claude,codex"))

    def test_a_change_that_was_ended_halfway_can_be_repeated(self):
        every = "claude,codex,antigravity"
        self.add(every)
        for client, name in hooks.CONFIG.items():
            with self.subTest(client=client):
                path = self.root / name
                entry = path.read_bytes()
                gui.perform("apps", self.root, clients=",".join(c for c in hooks.CONFIG if c != client))
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(entry)  # the program was ended before its store knew of it
                gui.perform("apps", self.root, clients=every)
                self.assertEqual((path.read_bytes(), gui.client_flags(self.root)), (entry, every))
        gui.perform("apps", self.root, clients="claude")
        self.assertFalse((self.root / hooks.CONFIG["antigravity"]).parent.exists())

    def test_the_third_app_brings_a_helper_that_knows_it(self):
        self.add("claude")
        folder = self.root / FOLDER
        files = {name: (folder / name).read_bytes() for name in json.loads((folder / MANIFEST).read_text())}
        older = files | {"codex_note.py": b"# an older version\n"}
        (folder / "codex_note.py").write_bytes(older["codex_note.py"])
        (folder / MANIFEST).write_bytes(hashes(older))
        gui.perform("apps", self.root, clients="claude,codex")
        self.assertEqual((folder / "codex_note.py").read_bytes(), older["codex_note.py"])  # as before
        gui.perform("apps", self.root, clients="claude,antigravity")
        self.assertEqual((folder / "codex_note.py").read_bytes(), files["codex_note.py"])

    def test_a_change_of_the_hooks_that_fails_leaves_every_file_as_it_was(self):
        self.add("claude")
        gui.cli(self.root, "--hooks", "disable")
        (self.root / ".codex").mkdir()
        (self.root / ".codex/hooks.json").write_text('{"mine": true}')
        put = hooks.put

        def full(path, *rest):
            if path.parent.name == ".agents":
                raise OSError
            put(path, *rest)
        for mode, broken in (("enable", patch.object(hooks, "begin", side_effect=OSError)), ("disable", patch.object(hooks, "put", full))):
            before = self.files()
            with self.subTest(mode=mode), broken, self.assertRaises(OSError):
                hooks.manage(self.root, mode, "claude,codex,antigravity", replace_checked)
            self.assertEqual((self.files(), (self.root / ".agents").exists()), (before, mode == "disable"))
            if mode == "enable":
                hooks.manage(self.root, mode, "claude,codex,antigravity", replace_checked)

    def test_reject_subfolder_and_changed_selected_root(self):
        sub = self.root / "nested"
        sub.mkdir()
        with self.assertRaises(gui.GuiError):
            gui.perform("add", sub, alias="Nested", clients="codex")
        self.assertFalse((sub / ".project-monitor").exists())
        self.add()
        self.root.rename(self.home / "old")
        self.make_git(self.root)
        with self.assertRaises(gui.GuiError):
            gui.perform("pause", self.root)
        self.assertTrue(gui.list_folders()[0]["issue"])

    def test_protect_unpaired_exclusive_trial_before_register_or_pair(self):
        trial = self.home / "trial"
        self.make_git(trial)
        gui.cli(trial, "--install", "--project", "Trial")
        gui.cli(trial, "--register-sender", "PM-Mac-Trial-Example")
        before = (self.home / ".project-monitor-sender/registry.sqlite").read_bytes()
        self.add()
        with patch.object(relay, "connect_project") as remote:
            with self.assertRaises(gui.GuiError):
                gui.perform("connect", self.root, origin=ORIGIN, pairing=lambda _: None, cancel=threading.Event())
            remote.assert_not_called()
        with self.assertRaises(gui.GuiError):
            gui.perform("pause", trial)
        rows = gui.list_folders()
        self.assertTrue(next(row for row in rows if row["path"] == str(trial))["protected"])
        self.assertEqual((self.home / ".project-monitor-sender/registry.sqlite").read_bytes(), before)

    @patch("desktop_jobs.check_sender", lambda *args: None)
    def test_connect_mock_first_pairing_only_future_chat_opt_in(self):
        self.add()
        invitations = []
        token = "b"*64
        code = "a"*48
        def pairing(value):
            invitations.append(value)
        versions = {"sender": None, "project": None, "workspace": None}
        def request(origin, action, secret, data, before=None):
            self.assertEqual(origin, ORIGIN)
            self.assertNotIn(action, ("upload", "chat", "auto-chat", "attachment"))
            if action == "pair-status":
                versions["sender"] = data["sender"]
                return {"ready": True}
            if action == "enroll":
                self.assertIsNone(invitations[-1])
                return {"sender": versions["sender"]}
            if action == "connect-project":
                versions.update(project=data["project"], workspace=data["workspace"])
                return {k: data[k] for k in ("project", "workspace", "discussion")} | {"enabled": 1}
            if action == "settings":
                return {"sender": versions["sender"], "routes": [
                    {"project": versions["project"], "workspace": versions["workspace"],
                     "version": 1, "enabled": 1, "detail": 0, "minutes": 60}]}
            if action == "ack":
                return {"version": data["version"]}
            if action == "folder-choice":
                self.assertEqual((data["mode"], data["minutes"]), ("off", 60))
                return {k: data[k] for k in ("version", "mode", "minutes")} | {"enabled": 1}
            raise AssertionError("Unexpected mocked action")
        from project_timer import ensure_sender
        with patch.object(relay, "request", side_effect=request), \
                patch.object(relay, "keyring", return_value=token), \
                patch.object(relay.secrets, "token_hex", side_effect=lambda n: {12:"d"*24, 16:"c"*32, 24:code, 32:token}[n]), \
                patch("project_timer.ensure_sender", return_value="Mock sender") as timer, \
                patch("builtins.print"):
            # The shared secrets module is also used by registration. Assign distinct
            # workspace and sender IDs as needed; one project needs no other IDs.
            gui.perform("connect", self.root, origin=ORIGIN, pairing=pairing, cancel=threading.Event())
            timer.assert_called_once()
        self.assertEqual(len(invitations), 2)
        self.assertIsNone(invitations[1])
        self.assertTrue(invitations[0].endswith(hashlib.sha256(code.encode()).hexdigest()))
        self.assertNotIn(code, invitations[0])
        row, = gui.list_folders()
        self.assertTrue(row["connected"])
        self.assertEqual((row["mode"], row["modes"], row["chats"]), ("off", ["off", "summary", "chat"], False))
        # Chats are a choice of their own, after the connection.
        with patch.object(folder_mode, "announce"):
            gui.perform("mode", self.root, mode="summary")
        with self.assertRaises(gui.GuiError):
            gui.perform("share", self.root, clients="claude")
        with self.assertRaises(gui.GuiError):
            gui.perform("share", self.root)
        gui.perform("share", self.root, clients="codex")
        self.assertTrue(gui.list_folders()[0]["chats"])
        gui.perform("unshare", self.root)
        self.assertFalse(gui.list_folders()[0]["chats"])
        gui.perform("stop_sharing", self.root)
        self.assertTrue(gui.list_folders()[0]["stopped"])
        gui.perform("resume_sharing", self.root)
        self.assertFalse(gui.list_folders()[0]["stopped"])

    def test_foreign_origin_blocks_grants_and_keeps_privacy_controls_without_git(self):
        self.add()
        with self.assertRaises(gui.GuiError):
            gui.perform("connect", self.root, origin="https://example.invalid",
                        pairing=lambda value: None, cancel=threading.Event())
        self.assertFalse((self.home / ".project-monitor-sender").exists())
        gui.cli(self.root, "--register-sender", "Fictional", "--include-discussion")
        with sender.registry() as db:
            foreign = "https://example.invalid"
            account = sender.sender_id(db)
            row = db.execute("SELECT " + gui.FIELDS + " FROM projects").fetchone()
            fingerprint = "c" * 64
            db.execute("CREATE TABLE destination(id INTEGER PRIMARY KEY,pin TEXT)")
            db.execute("INSERT INTO destination VALUES (1,?)", (gui.encode(relay.destination(foreign, account)),))
            db.execute("CREATE TABLE relay(id INTEGER PRIMARY KEY,origin TEXT,fingerprint TEXT,confirmed INTEGER)")
            db.execute("INSERT INTO relay VALUES (1,?,?,1)", (foreign, fingerprint))
            db.execute("CREATE TABLE timer_projects(workspace TEXT,identity TEXT)")
            db.execute("INSERT INTO timer_projects VALUES (?,?)", (row[3], relay.timer_identity(row, foreign, account, fingerprint)))
        self.assertFalse(gui.list_folders()[0]["connected"])
        with self.assertRaises(gui.GuiError):
            gui.perform("share", self.root, clients="codex")
        with self.assertRaises(gui.GuiError):
            gui.perform("start", self.root, clients="codex")
        with self.assertRaises(gui.GuiError):
            gui.perform("connect", self.root, origin=ORIGIN, pairing=lambda value: None, cancel=threading.Event())
        with self.assertRaises(gui.GuiError):
            gui.perform("add", self.root, alias="Fictional", clients="codex")
        (self.root / ".git").rename(self.root / "former-git")
        gui.perform("pause", self.root)
        gui.perform("unshare", self.root)
        gui.perform("stop_sharing", self.root)
        gui.perform("stop", self.root)
        status, = gui.list_folders()
        self.assertTrue(status["paused"])
        self.assertTrue(status["stopped"])
        self.assertFalse(status["clients"])
        self.assertEqual((status["issue"], status["modes"]), ("Git folder not found", ["off"]))
        (self.root / "former-git").rename(self.root / ".git")
        with self.assertRaises(gui.GuiError):
            gui.perform("resume", self.root)
        with self.assertRaises(gui.GuiError):
            gui.perform("resume_sharing", self.root)

    def test_unconfirmed_existing_pairing_stops_before_requests(self):
        self.add()
        gui.cli(self.root, "--register-sender", "Fictional", "--include-discussion")
        with sender.registry() as db:
            db.execute("CREATE TABLE relay(id INTEGER PRIMARY KEY,origin TEXT,fingerprint TEXT,confirmed INTEGER)")
            db.execute("INSERT INTO relay VALUES (1,?,?,0)", (ORIGIN, "c" * 64))
        before = (self.home / ".project-monitor-sender/registry.sqlite").read_bytes()
        with patch.object(relay, "request") as request, patch.object(relay, "keyring") as vault:
            with self.assertRaisesRegex(gui.GuiError, "pairing is not confirmed"):
                gui.perform("connect", self.root, origin=ORIGIN, pairing=lambda value: None, cancel=threading.Event())
            request.assert_not_called()
            vault.assert_not_called()
        self.assertEqual((self.home / ".project-monitor-sender/registry.sqlite").read_bytes(), before)

    @patch("desktop_jobs.check_sender", lambda *args: None)
    def test_pair_callback_cancellation_no_enrollment(self):
        self.add()
        cancelled = threading.Event()
        def pairing(_):
            cancelled.set()
        with patch.object(relay, "request") as request, patch.object(relay, "keyring") as vault:
            with self.assertRaises(gui.GuiError):
                gui.perform("connect", self.root, origin=ORIGIN, pairing=pairing, cancel=cancelled)
            request.assert_not_called()
            vault.assert_not_called()
        self.assertFalse(gui.list_folders()[0]["connected"])


if __name__ == "__main__":
    unittest.main()
