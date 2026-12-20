"""Exercise the GUI-installed Mac hooks with fictional, current-turn payloads.

No native client trust, account, historic conversation reads, or network is
involved. The command from each installed project hook is run on synthetic stdin.
"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import conversation_hooks as hooks
import desktop_support as desktop
import github_sender as sender
import gui_actions as gui
import lifecycle
import relay_sender as relay


@unittest.skipUnless(sys.platform == "darwin", "Mac installed-command fixture")
class DualCapture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="pm-dual-capture-")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        isolated = patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
                              CODEX_HOME=str(self.home / ".codex"),
                              CLAUDE_CONFIG_DIR=str(self.home / ".claude"))
        isolated.start()
        self.addCleanup(isolated.stop)
        self.root = self.home / "selected project"
        self.other = self.home / "unselected project"
        for root in (self.root, self.other):
            root.mkdir()
            self.git(root, "init", "-q", "--template=", "--initial-branch=main", ".")
        self.nested = self.root / "nested"
        self.nested.mkdir()
        self.source = self.root / "study.py"
        self.source.write_text("# User research source\n", encoding="utf-8")
        self.instructions = self.root / "AGENTS.md"
        self.instructions.write_text("# User instructions\n", encoding="utf-8")
        self.other_hook = {"hooks": [{"type": "command", "command": "fictional-other-hook"}]}
        self.original_config = {"hooks": {hooks.STOP: [self.other_hook]}, "custom": True}
        for relative in hooks.CONFIG.values():
            path = self.root / relative
            path.parent.mkdir()
            path.write_text(json.dumps(self.original_config), encoding="utf-8")
        # These are fictional native files. Neither client need be installed or signed in.
        self.transcripts = {}
        for client, folder in (("codex", ".codex/sessions"), ("claude", ".claude/projects")):
            path = self.home / folder / "fictional.jsonl"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({"role": "user", "content": "OLD-NATIVE-HISTORY"}) + "\n",
                            encoding="utf-8")
            self.transcripts[client] = path
        gui.perform("add", self.root, alias="Fictional", clients="claude,codex")
        self.commands = {}
        for client, relative in hooks.CONFIG.items():
            settings = json.loads((self.root / relative).read_bytes())
            self.commands[client] = {}
            for event in (hooks.PROMPT, hooks.STOP):
                commands = [entry["command"] for group in settings["hooks"][event] for entry in group["hooks"]
                            if "--receive-hook" in entry["command"]]
                self.assertEqual(len(commands), 1)
                self.commands[client][event] = shlex.split(commands[0])

    def git(self, root, *args):
        command, env = desktop.git_command()
        return subprocess.run([*command, *args], cwd=root, env=env, capture_output=True, check=True)

    def emit(self, client, event, number, text, *, execute_in=None, ok=True, **fields):
        """Simulate the hook delivery contract, without any client trust operation."""
        body = {"hook_event_name": event, "session_id": "fictional-session-" + client,
                "cwd": str(self.root), "transcript_path": str(self.transcripts[client]),
                "assistant_thinking": "IGNORED-INTERNAL-THINKING",
                "tool_output": "IGNORED-TOOL-OUTPUT", "tool_input": "IGNORED-TOOL-INPUT",
                "messages": [{"role": "assistant", "content": "IGNORED-INTERMEDIATE-REPLY"}]}
        if client == "codex":
            body["turn_id"] = f"fictional-turn-{number}"
        body["prompt" if event == hooks.PROMPT else "last_assistant_message"] = text
        body.update(fields)
        result = subprocess.run(self.commands[client][event], cwd=execute_in or self.root,
                                input=json.dumps(body).encode(), capture_output=True, timeout=20)
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr.decode())
            if event == hooks.STOP:
                self.assertEqual(json.loads(result.stdout), {})
            else:
                self.assertEqual(result.stdout, b"")
        else:
            self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(b"IGNORED-", result.stdout + result.stderr)

    def turn(self, client, number, prompt, answer, **fields):
        self.emit(client, hooks.PROMPT, number, prompt, **fields)
        self.emit(client, hooks.STOP, number, answer, **fields)

    def rows(self):
        with hooks.store(self.root) as db:
            return db.execute("SELECT client,question,reply FROM turns ORDER BY seq").fetchall()

    def test_installed_dual_hooks_capture_current_prompt_and_final_reply(self):
        status, = gui.list_folders()
        self.assertEqual(status["clients"], "claude,codex")
        self.assertFalse(status["connected"])
        self.assertFalse(status["chats"])
        self.assertFalse((self.home / ".project-monitor-sender").exists())
        self.assertEqual(self.rows(), [])
        for client in ("codex", "claude"):
            self.emit(client, hooks.PROMPT, 1, "Question for " + client)
        for client in ("claude", "codex"):
            self.emit(client, hooks.STOP, 1, "Final answer from " + client)
        self.assertEqual(gui.observed_clients(self.root, "claude,codex"), ["claude", "codex"])
        with hooks.store(self.root) as db:
            db.execute("DELETE FROM controls WHERE key GLOB 'setup-start/*'")
            db.commit()
        self.assertEqual(gui.observed_clients(self.root, "claude,codex"), [])
        self.assertEqual(self.rows(), [(client, "Question for " + client, "Final answer from " + client)
                                       for client in ("codex", "claude")])
        with hooks.store(self.root) as db:
            identities = db.execute("SELECT chat,turn FROM turns ORDER BY seq").fetchall()
            self.assertRegex(identities[0][0], r"^codex-[0-9a-f]{16}$")
            self.assertRegex(identities[0][1], r"^[0-9a-f]{64}$")
            self.assertRegex(identities[1][0], r"^claude-[0-9a-f]{16}$")
            self.assertIsNone(identities[1][1])
        for relative in (*hooks.CONFIG.values(), hooks.DB):
            self.git(self.root, "check-ignore", "-q", "--", relative)
        self.assertFalse((self.other / ".project-monitor").exists())

    def test_wrong_root_and_subagent_payloads_never_capture(self):
        for client in ("codex", "claude"):
            for wrong in (self.other, self.nested):
                with self.subTest(client=client, wrong=wrong.name):
                    self.emit(client, hooks.PROMPT, 1, "Wrong reported folder", cwd=str(wrong), ok=False)
                    self.emit(client, hooks.PROMPT, 1, "Wrong execution folder", execute_in=wrong, ok=False)
            self.turn(client, 2, "Delegated prompt", "Delegated answer", agent_id="fictional-agent")
            self.turn(client, 3, "Agent prompt", "Agent answer", agent_type="worker")
            self.turn(client, 4, "Recursive prompt", "Recursive answer", stop_hook_active=True)
        self.assertEqual(self.rows(), [])

    def test_private_markers_machine_notices_and_standalone_replies(self):
        for client in ("codex", "claude"):
            with self.subTest(client=client):
                self.emit(client, hooks.STOP, 1, "Unmatched answer")
                self.turn(client, 2, "[private] Fictional question", "Reply to private question")
                self.turn(client, 3, "Off the record please", "Reply to excluded question")
                self.turn(client, 4, "Normal question", "password: made-up-credential")
                self.turn(client, 5, "<task-notification> Fictional task", "Reply to task")
                self.turn(client, 6, "Fictional public question", "Fictional public answer")
        recorded = self.rows()
        for client in ("codex", "claude"):
            self.assertEqual([(q, a) for source, q, a in recorded if source == client],
                             [(None, None), (None, None), ("Normal question", None), (None, None),
                              ("Fictional public question", "Fictional public answer")])

    def connect_mock(self, setup=False, share=True):
        """Use the GUI's actual local pairing and consent logic with an in-memory relay."""
        versions = {}
        def request(origin, action, token, data, before=None):
            self.assertEqual(origin, gui.ORIGIN)
            if action == "pair-status":
                versions["sender"] = data["sender"]
                return {"ready": True}
            if action == "enroll":
                return {"sender": versions["sender"]}
            if action == "connect-project":
                versions.update(project=data["project"], workspace=data["workspace"])
                return {k: data[k] for k in ("project", "workspace", "discussion")} | {"enabled": 1}
            if action == "settings":
                return {"sender": versions["sender"], "routes": [
                    {"project": versions["project"], "workspace": versions["workspace"],
                     "version": 1, "enabled": 1, "detail": 1, "minutes": 60}]}
            if action == "ack":
                return {"version": data["version"]}
            self.fail("Unexpected mock-relay operation: " + action)
        with patch.object(relay, "request", side_effect=request), \
                patch.object(relay, "keyring", return_value="b" * 64), \
                patch.object(relay.secrets, "token_hex", side_effect=lambda n: {12: "d" * 24, 16: "c" * 32,
                                                                                24: "a" * 48, 32: "b" * 64}[n]), \
                patch("desktop_jobs.check_sender"), patch("project_timer.ensure_sender"), patch("builtins.print"):
            if setup:
                return gui.perform("setup", self.other, alias="Other", clients="claude,codex",
                                   origin=gui.ORIGIN, match=False, share=share,
                                   pairing=lambda _: None, cancel=threading.Event())
            gui.perform("connect", self.root, origin=gui.ORIGIN, pairing=lambda _: None, cancel=threading.Event())
        gui.perform("share", self.root, clients="claude,codex")

    def check_setup(self, share):
        self.assertEqual(gui.suggestions(self.other)["detected"], "claude,codex")
        self.connect_mock(setup=True, share=share)
        rows = {row["path"]: row for row in gui.list_folders()}
        self.assertFalse(rows[str(self.root)]["connected"])
        row = rows[str(self.other)]
        self.assertTrue(row["connected"])
        self.assertEqual(row["chats"], share)
        self.assertEqual(bool(row.get("reviewFolder")), share)
        self.assertEqual(row["clients"], "claude,codex")
        self.assertEqual(gui.suggestions(self.other)["alias"], "Other")

    def test_setup_summaries(self):
        self.check_setup(False)

    def test_setup_with_local_opt_in(self):
        self.check_setup(True)

    def test_setup_rejects_extra_path_and_nonboolean_consent(self):
        import dashboard
        session = dashboard.Session(gui, lambda: self.other)
        data = dict(action="setup", key="pick", clients="codex", alias="Other",
                    share=False, match=False, confirmed=True)
        for invalid in (dict(data, path=str(self.root)), dict(data, share=1), dict(data, confirmed=False),
                        {k: v for k, v in data.items() if k != "match"}):
            session.pick = ("pick", self.other, self.other.stat())
            with self.assertRaises(dashboard.Problem):
                session.handle(invalid)
            with self.assertRaises(dashboard.Problem):
                session.handle(data)
        self.assertFalse((self.other / ".project-monitor").exists())

    def test_only_post_consent_completed_turns_are_eligible(self):
        for client in ("codex", "claude"):
            self.turn(client, 1, "Before connection", "Older answer")
        self.connect_mock()
        for client in ("codex", "claude"):
            self.turn(client, 2, "After consent but before synchronization", "Unarmed answer")
            self.emit(client, hooks.PROMPT, 3, "Prompt before synchronization")
        with sender.registry() as db:
            account = sender.sender_id(db)
            project, = db.execute("SELECT " + gui.FIELDS + " FROM projects").fetchall()
        since = int(datetime.now(timezone.utc).timestamp() * 1000)
        with patch.object(relay, "auto_policy", return_value=since):
            self.assertTrue(relay.sync_automatic(project, account, gui.ORIGIN, "fictional", 1, True))
        for client in ("codex", "claude"):
            self.emit(client, hooks.STOP, 3, "Reply after synchronization")
            self.turn(client, 4, "Future " + client + " question", "Future " + client + " answer")
        with sender.workspace(self.root / sender.STATE) as (pub, host):
            stamp = hooks.automatic_stamp(pub)
            prefix = "auto-pending/" + stamp + "/"
            with hooks.store(self.root) as db:
                keys = db.execute("SELECT key FROM controls WHERE key GLOB ? ORDER BY key", (prefix + "*",)).fetchall()
                sequences = db.execute("SELECT seq FROM turns").fetchall()
            self.assertEqual(len(keys), 2)
            eligible = {int(key[len(prefix):]) for key, in keys}
            payloads = []
            for seq, in sequences:
                if seq in eligible:
                    _, payload, _ = relay.exchange(pub, host, account, project, gui.ORIGIN, seq, automatic=stamp)
                    payloads.append((payload["client"], payload["question"], payload["answer"]))
                else:
                    with self.assertRaises(relay.ChatBlocked):
                        relay.exchange(pub, host, account, project, gui.ORIGIN, seq, automatic=stamp)
            self.assertCountEqual(payloads, [(c, "Future " + c + " question", "Future " + c + " answer")
                                            for c in ("codex", "claude")])

    def test_remove_retires_both_hooks_preserves_project_and_stops_stale_commands(self):
        for client in ("codex", "claude"):
            self.turn(client, 1, "Keep question", "Keep answer")
        saved = self.rows()
        gui.perform("remove", self.root, expected=lifecycle.snapshot(gui.list_folders()))
        self.assertEqual(gui.list_folders(), [])
        for relative in hooks.CONFIG.values():
            self.assertEqual(json.loads((self.root / relative).read_bytes()), self.original_config)
        for client in ("codex", "claude"):
            self.turn(client, 2, "After removal", "After removal answer")
        self.assertEqual(self.rows(), saved)
        self.assertEqual(self.instructions.read_text(), "# User instructions\n")
        self.assertEqual(self.source.read_text(), "# User research source\n")
        self.assertTrue((self.root / ".git").is_dir())


if __name__ == "__main__":
    unittest.main()
