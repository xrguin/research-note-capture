"""Exercise the GUI-installed hooks with fictional, current-turn payloads.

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
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import conversation_hooks as hooks
import daily_line
import desktop_support as desktop
import github_sender as sender
import gui_actions as gui
import lifecycle
import live_feed
import relay_sender as relay


CHAT = "00000000-0000-4000-8000-000000000001"
CROSS_SESSION = ('<cross-session-message from="local_11111111-2222-4333-8444-555555555555" '
                 'from-name="Fictional session">\nA research note.\n</cross-session-message>')


def step(number, kind, content=None, **fields):
    """One line of a transcript of Antigravity."""
    made = {"step_index": number, "source": "MODEL", "type": kind, "status": "DONE",
            "created_at": f"2026-12-23T21:{number // 60:02}:{number % 60:02}Z", "content": content, **fields}
    return {key: value for key, value in made.items() if value is not None}


def asked(number, text, **fields):
    return step(number, "USER_INPUT", f"<USER_REQUEST>\n{text}\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\n"
                "IGNORED-METADATA\n</ADDITIONAL_METADATA>", **fields)


def said(number, text, **fields):
    return step(number, "PLANNER_RESPONSE", text, **{"thinking": "IGNORED-THINKING", **fields})


def runs_here():
    """On Windows the hook commands need a standard login. With an elevated one, Administrators own new files."""
    if sys.platform != "win32":
        return True
    import setup_desktop
    try:
        setup_desktop.check_windows_owner()
        return True
    except setup_desktop.SetupError:
        return False


def main():
    if sys.platform == "win32":
        # A test login inherits the temporary folder of the runner. Use its own.
        from win32com.shell import shell, shellcon
        tempfile.tempdir = shell.SHGetFolderPath(0, shellcon.CSIDL_LOCAL_APPDATA, 0, 0)
    unittest.main()


@unittest.skipUnless(runs_here(), "Needs a standard Windows login")
class DualCapture(unittest.TestCase):
    APPS = "claude,codex,antigravity"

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
        shared = {"hooks": {hooks.STOP: [self.other_hook]}, "custom": True}
        self.original_config = {"claude": shared, "codex": shared, "antigravity": {"other": {"Stop": self.other_hook["hooks"]}}}
        for client, relative in hooks.CONFIG.items():
            path = self.root / relative
            path.parent.mkdir()
            path.write_text(json.dumps(self.original_config[client]), encoding="utf-8")
        # These are fictional native files. Neither client need be installed or signed in.
        self.transcripts = {}
        for client, folder in (("codex", ".codex/sessions"), ("claude", ".claude/projects")):
            path = self.home / folder / "fictional.jsonl"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({"role": "user", "content": "OLD-NATIVE-HISTORY"}) + "\n",
                            encoding="utf-8")
            self.transcripts[client] = path
        self.steps = {}
        gui.perform("add", self.root, alias="Fictional", clients=self.APPS)
        gui.perform("mode", self.root, mode="summary")
        self.commands = {}
        for client in self.APPS.split(","):
            settings = json.loads((self.root / hooks.CONFIG[client]).read_bytes())
            self.commands[client] = {}
            for event in (hooks.PROMPT, hooks.STOP):
                entries = [entry for group in settings["hooks"][event] for entry in group["hooks"]] if "hooks" in settings else (
                    settings["project-monitor"]["PreInvocation" if event == hooks.PROMPT else "Stop"])
                commands = [entry["command"] for entry in entries if "--receive-hook" in entry["command"]]
                self.assertEqual(len(commands), 1)
                self.commands[client][event] = shlex.split(commands[0])

    def git(self, root, *args):
        command, env = desktop.git_command()
        return subprocess.run([*command, *args], cwd=root, env=env, capture_output=True, check=True)

    def emit(self, client, event, number, text, *, execute_in=None, ok=True, **fields):
        """Simulate the hook delivery contract, without any client trust operation."""
        body = {"hook_event_name": event, "session_id": "fictional-session-" + client,
                "cwd": str(self.root), "transcript_path": str(self.transcripts.get(client)),
                "assistant_thinking": "IGNORED-INTERNAL-THINKING",
                "tool_output": "IGNORED-TOOL-OUTPUT", "tool_input": "IGNORED-TOOL-INPUT",
                "messages": [{"role": "assistant", "content": "IGNORED-INTERMEDIATE-REPLY"}]}
        if client == "codex":
            body["turn_id"] = f"fictional-turn-{number}"
        body["prompt" if event == hooks.PROMPT else "last_assistant_message"] = text
        if client == "antigravity":
            body = self.native(event, text, fields.get("conversationId") or CHAT)
        body.update(fields)
        result = subprocess.run(self.commands[client][event], cwd=execute_in or self.root,
                                input=json.dumps(body).encode(), capture_output=True, timeout=20)
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr.decode())
            if client == "antigravity" and event == hooks.PROMPT:
                self.assertIn(json.loads(result.stdout), ({}, {"injectSteps": [{"systemMessage": {
                    "systemMessage": daily_line.ASK}}]}))
            elif event == hooks.STOP:
                self.assertEqual(json.loads(result.stdout), {})
            elif result.stdout:  # nothing but the request for the daily sentence
                self.assertEqual(json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"], daily_line.ASK)
        else:
            self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(b"IGNORED-", result.stdout + result.stderr)
        return result.stdout

    def native(self, event, text, chat=CHAT, **fields):
        """An event of Antigravity. The words of the exchange stand in its transcript, where a text goes first."""
        path = self.home / ".gemini/antigravity/brain" / chat / ".system_generated/logs/transcript_full.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        steps, now = self.steps.setdefault(chat, []), datetime.now(timezone.utc).isoformat()
        if text is not None:
            steps.append((asked if event == hooks.PROMPT else said)(len(steps), text, created_at=now))
        path.write_text("".join(json.dumps(one) + "\n" for one in steps), encoding="utf-8")
        body = {"conversationId": chat, "rootConversationId": chat, "cwd": str(self.root),
                "workspacePaths": [str(self.root)], "transcriptPath": str(path)}
        if event == hooks.PROMPT:
            return {**body, "hookEventName": "PreInvocation", "invocationNum": 0, "initialNumSteps": len(steps),
                    "lastUserInput": text, **fields}
        return {**body, "hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "error": "", "executionNum": 0,
                "fullyIdle": True, "continuationActive": False, **fields}

    def turn(self, client, number, prompt, answer, **fields):
        self.emit(client, hooks.PROMPT, number, prompt, **fields)
        self.emit(client, hooks.STOP, number, answer, **fields)

    def rows(self):
        with hooks.store(self.root) as db:
            return db.execute("SELECT client,question,reply FROM turns ORDER BY seq").fetchall()

    def test_installed_dual_hooks_capture_current_prompt_and_final_reply(self):
        status, = gui.list_folders()
        self.assertEqual(status["clients"], self.APPS)
        self.assertFalse(status["connected"])
        self.assertFalse(status["chats"])
        self.assertFalse((self.home / ".project-monitor-sender").exists())
        self.assertEqual(self.rows(), [])
        for client in ("codex", "claude", "antigravity"):
            self.emit(client, hooks.PROMPT, 1, "Question for " + client)
        for client in ("claude", "antigravity", "codex"):
            self.emit(client, hooks.STOP, 1, "Final answer from " + client)
        # On Summary only the times are kept.
        self.assertEqual(self.rows(), [("codex", "", None), ("claude", "", None), ("antigravity", "", None)])
        with hooks.store(self.root) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM turns WHERE asked<answered").fetchone(), (3,))
        self.assertEqual(gui.observed_clients(self.root, self.APPS), ["claude", "codex", "antigravity"])
        with hooks.store(self.root) as db:
            identities = db.execute("SELECT chat,turn FROM turns ORDER BY seq").fetchall()
            self.assertRegex(identities[0][0], r"^codex-[0-9a-f]{16}$")
            self.assertRegex(identities[0][1], r"^[0-9a-f]{64}$")
            self.assertRegex(identities[1][0], r"^claude-[0-9a-f]{16}$")
            self.assertIsNone(identities[1][1])
            self.assertRegex(identities[2][0], r"^antigravity-[0-9a-f]{16}$")
            self.assertRegex(identities[2][1], r"^0@2")  # where the exchange begins in the transcript
        for relative in (*hooks.CONFIG.values(), hooks.DB):
            self.git(self.root, "check-ignore", "-q", "--", relative)
        self.assertFalse((self.other / ".project-monitor").exists())
        # On Chat, once the website has confirmed it, also the words.
        self.connect_mock()
        self.consent()
        for client in ("codex", "claude", "antigravity"):
            self.emit(client, hooks.PROMPT, 2, "Question for " + client)
        for client in ("claude", "antigravity", "codex"):
            self.emit(client, hooks.STOP, 2, "Final answer from " + client)
        self.assertEqual(self.rows()[3:], [(client, "Question for " + client, "Final answer from " + client)
                                           for client in ("codex", "claude", "antigravity")])

    def test_only_an_app_whose_hook_is_new_or_changed_is_waited_for(self):
        """An app can ask for its approval again where its hook changes. The window waits for a sign of that app only."""
        def waited_for(clients=None):
            """What both pages say, after this choice of the recording apps."""
            if clients:
                gui.perform("apps", self.root, clients=clients)
            with hooks.store(self.root) as db:
                waiting = hooks.waited_for(self.root, live_feed.turns_query("2026-01-01")(db)[2])
            row, = gui.list_folders()
            self.assertEqual(row["observed"], [c for c in row["clients"].split(",") if c not in waiting])
            return waiting

        def marks(sql):
            with hooks.store(self.root) as db, db:
                db.execute(sql + " WHERE key GLOB 'setup-start/*'")

        numbers = iter(range(1, 100))

        def turn(client):
            self.turn(client, next(numbers), "A question", "An answer")

        files = {client: self.root / name for client, name in hooks.CONFIG.items()}
        self.assertEqual(waited_for(), [*files])  # none has run so far
        for client in files:
            turn(client)
        self.assertEqual(waited_for(self.APPS), [])
        self.assertEqual(waited_for("claude,codex"), [])
        self.assertEqual(waited_for(self.APPS), ["antigravity"])
        turn("antigravity")
        # Others write into the same files, in their own layout. Ours stays in its place.
        for client, path in files.items():
            config = json.loads(path.read_bytes())
            if client == "antigravity":
                config = {"first": {"Stop": self.other_hook["hooks"]}, **config}
            else:
                config["hooks"][hooks.STOP].append(self.other_hook)
            path.write_text(json.dumps(config), encoding="utf-8")
        before = {client: path.read_bytes() for client, path in files.items()}
        self.assertEqual(waited_for(self.APPS), [])
        self.assertEqual({client: path.read_bytes() for client, path in files.items()}, before)
        for client, encoding in (("claude", "utf-8-sig"), ("codex", "utf-16"), ("antigravity", "utf-16")):
            with self.subTest(client=client, encoding=encoding):  # not every app can read these
                files[client].write_text(before[client].decode(), encoding=encoding)
                self.assertEqual(waited_for(self.APPS), [client])
                self.assertEqual(json.loads(files[client].read_bytes().decode()), json.loads(before[client]))
                turn(client)
        self.assertEqual(waited_for(), [])
        files["codex"].write_text(json.dumps(self.original_config["codex"]), encoding="utf-8")
        self.assertEqual(waited_for(self.APPS), ["codex"])  # somebody had taken ours out
        turn("codex")
        ours = files["codex"].read_bytes()
        self.assertEqual(waited_for("claude,antigravity"), [])
        files["codex"].write_bytes(ours)
        self.assertEqual(waited_for(self.APPS), ["codex"])  # it is in the file, but that change was ended halfway
        turn("codex")
        # Up to 4c55ae3 every choice of the apps set the marks anew. The first version had none.
        for sql in ("UPDATE controls SET value=(SELECT max(seq) FROM turns)", "DELETE FROM controls"):
            with self.subTest(sql=sql):
                marks(sql)
                self.assertEqual(waited_for(), [])
        os.utime(files["claude"])
        self.assertEqual(waited_for(), ["claude"])

    def test_wrong_root_and_subagent_payloads_never_capture(self):
        # Subfolders of the project are recorded since version 23. See test_chat_rules.
        for client in ("codex", "claude"):
            for execute_in in (self.root, self.other):
                with self.subTest(client=client, execute_in=execute_in.name):
                    self.emit(client, hooks.PROMPT, 1, "Wrong reported folder", cwd=str(self.other),
                              execute_in=execute_in, ok=False)
            self.turn(client, 2, "Delegated prompt", "Delegated answer", agent_id="fictional-agent")
            self.turn(client, 3, "Agent prompt", "Agent answer", agent_type="worker")
            self.turn(client, 4, "Recursive prompt", "Recursive answer", stop_hook_active=True)
        self.assertEqual(self.rows(), [])

    def test_private_markers_machine_notices_and_standalone_replies(self):
        self.connect_mock()
        self.consent()
        for client in ("codex", "claude", "antigravity"):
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
                             [(None, None), (None, None), ("", None), (None, None),
                              ("Fictional public question", "Fictional public answer")])
        # Whether a person wrote a message is known in Antigravity only with the reply.
        self.assertEqual([(q, a) for source, q, a in recorded if source == "antigravity"],
                         [(None, None), (None, None), ("", None), ("", None),
                          ("Fictional public question", "Fictional public answer")])

    def test_cross_session_filter_only_excludes_whole_claude_machine_prompts(self):
        self.connect_mock()
        self.consent()
        second = CROSS_SESSION.replace("555555555555", "666666666666").replace(
            "Fictional session", "Another fictional session")
        skipped = [CROSS_SESSION, " \n" + CROSS_SESSION + "\t\n" + second + "\n", CROSS_SESSION + second]
        kept = [
            "Explain this example:\n" + CROSS_SESSION,
            CROSS_SESSION + "\nWhat does this mean?",
            CROSS_SESSION + "\nA human request between notices.\n" + second,
            "```xml\n" + CROSS_SESSION + "\n```",
            "'" + CROSS_SESSION + "'",
            CROSS_SESSION.replace("local_", "remote_"),
            CROSS_SESSION.replace("11111111", "not_uuid"),
            CROSS_SESSION.replace(' from-name="Fictional session"', ""),
            CROSS_SESSION.replace("Fictional session", ""),
            CROSS_SESSION.replace(' from-name=', ' extra="value" from-name='),
            CROSS_SESSION.replace('"', "'"),
            CROSS_SESSION.replace("cross-session-message", "Cross-session-message"),
            CROSS_SESSION.replace("\nA research note.\n", second),
            CROSS_SESSION.replace("</cross-session-message>", "</cross-session-message >"),
            CROSS_SESSION.replace("</cross-session-message>", ""),
            CROSS_SESSION.replace("<", "&lt;").replace(">", "&gt;"),
        ]
        for body in skipped:
            with self.subTest(body=body):
                self.assertTrue(hooks.cross_session_prompt("claude", body))
                self.assertFalse(hooks.cross_session_prompt("codex", body))
        self.emit("claude", hooks.PROMPT, 1, "An earlier human question")
        for number, body in enumerate(skipped, 2):
            self.turn("claude", number, body, "Machine response")
        # The reply that follows belongs to the question a person left open, never to the envelope.
        expected = [("claude", "An earlier human question", "Machine response")] + [("claude", None, None)] * len(skipped)
        for number, body in enumerate(kept, 10):
            with self.subTest(body=body):
                self.assertFalse(hooks.cross_session_prompt("claude", body))
                self.turn("claude", number, body, "An ordinary answer")
            expected.append(("claude", body, "An ordinary answer"))
        self.turn("claude", 30, "Show the envelope format", CROSS_SESSION)
        self.turn("codex", 1, CROSS_SESSION, "Response to a quoted format")
        expected.extend([("claude", "Show the envelope format", CROSS_SESSION),
                         ("codex", CROSS_SESSION, "Response to a quoted format")])
        self.assertEqual(self.rows(), expected)

    def connect_mock(self, setup=False):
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
            if action == "folder-choice":
                self.assertEqual(set(data), {"project", "workspace", "version", "mode", "minutes"})
                versions.setdefault("choices", []).append((data["mode"], data["minutes"]))
                return {k: data[k] for k in ("version", "mode", "minutes")} | {"enabled": 1}
            self.fail("Unexpected mock-relay operation: " + action)
        with patch.object(relay, "request", side_effect=request), \
                patch.object(relay, "keyring", return_value="b" * 64), \
                patch.object(relay.secrets, "token_hex", side_effect=lambda n: {12: "d" * 24, 16: "c" * 32,
                                                                                24: "a" * 48, 32: "b" * 64}[n]), \
                patch("desktop_jobs.check_sender"), patch("project_timer.ensure_sender"), patch("builtins.print"):
            if setup:
                return gui.perform("setup", self.other, alias="Other", clients="claude,codex",
                                   origin=gui.ORIGIN, match=False, pairing=lambda _: None, cancel=threading.Event())
            gui.perform("connect", self.root, origin=gui.ORIGIN, pairing=lambda _: None, cancel=threading.Event())
        gui.perform("share", self.root, clients=self.APPS)

    def consent(self):
        """The website confirms automatic sharing from this moment on. Only then are words kept."""
        with sender.registry() as db:
            self.account = sender.sender_id(db)
            self.project, = db.execute("SELECT " + gui.FIELDS + " FROM projects").fetchall()
        self.since = int(datetime.now(timezone.utc).timestamp() * 1000)
        with patch.object(relay, "auto_policy", return_value=self.since):
            self.assertTrue(relay.sync_automatic(self.project, self.account, gui.ORIGIN, "fictional", 1, True))

    def test_setup_connects_a_folder_that_stays_off(self):
        with patch.multiple(gui, sys=SimpleNamespace(platform="linux"), shutil=SimpleNamespace(which=lambda name: None)):
            # What this computer has does not count.
            self.assertEqual(gui.suggestions(self.other)["detected"], "claude,codex")
            (self.home / ".gemini/antigravity").mkdir(parents=True)
            self.assertEqual(gui.suggestions(self.other)["detected"], "claude,codex,antigravity")
        self.connect_mock(setup=True)
        rows = {row["path"]: row for row in gui.list_folders()}
        self.assertFalse(rows[str(self.root)]["connected"])
        row = rows[str(self.other)]
        self.assertEqual((row["connected"], row["mode"], row["chats"], row["clients"]),
                         (True, "off", False, "claude,codex"))
        self.assertEqual(row["modes"], ["off", "summary", "chat"])
        self.assertEqual(gui.suggestions(self.other)["alias"], "Other")

    def test_setup_rejects_extra_path_and_nonboolean_consent(self):
        import dashboard
        session = dashboard.Session(gui, lambda: self.other)
        data = dict(action="setup", key="pick", clients="codex", alias="Other", match=False, confirmed=True)
        for invalid in (dict(data, path=str(self.root)), dict(data, share=1), dict(data, confirmed=False),
                        {k: v for k, v in data.items() if k != "match"}):
            session.pick = ("pick", self.other, self.other.stat())
            with self.assertRaises(dashboard.Problem):
                session.handle(invalid)
            with self.assertRaises(dashboard.Problem):
                session.handle(data)
        self.assertFalse((self.other / ".project-monitor").exists())

    def test_only_post_consent_completed_turns_are_eligible(self):
        clients = "codex", "claude", "antigravity"
        for client in clients:
            self.turn(client, 1, "Before connection", "Older answer")
        self.connect_mock()
        for client in clients:
            self.turn(client, 2, "After consent but before synchronization", "Unarmed answer")
            self.emit(client, hooks.PROMPT, 3, "Prompt before synchronization")
        with sender.registry() as db:
            account = sender.sender_id(db)
            project, = db.execute("SELECT " + gui.FIELDS + " FROM projects").fetchall()
        since = int(datetime.now(timezone.utc).timestamp() * 1000)
        with patch.object(relay, "auto_policy", return_value=since):
            self.assertTrue(relay.sync_automatic(project, account, gui.ORIGIN, "fictional", 1, True))
        for client in clients:
            self.emit(client, hooks.STOP, 3, "Reply after synchronization")
            self.turn(client, 4, "Future " + client + " question", "Future " + client + " answer")
        with sender.workspace(self.root / sender.STATE) as (pub, host):
            stamp = hooks.automatic_stamp(pub)
            prefix = "auto-pending/" + stamp + "/"
            with hooks.store(self.root) as db:
                keys = db.execute("SELECT key FROM controls WHERE key GLOB ? ORDER BY key", (prefix + "*",)).fetchall()
                sequences = db.execute("SELECT seq FROM turns").fetchall()
            self.assertEqual(len(keys), 3)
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
                                            for c in clients])

    def test_a_consent_is_given_for_the_apps_in_any_order(self):
        """Version 23 knew two of them the other way round, and what a person allowed there stays valid."""
        self.connect_mock()
        with sender.registry() as db:
            account = sender.sender_id(db)
            project, = db.execute("SELECT " + gui.FIELDS + " FROM projects").fetchall()
        with sender.workspace(self.root / sender.STATE) as (pub, _), hooks.store(self.root) as db:
            commands = {client: hooks.configured(db, client) for client in reversed(hooks.CONFIG)}
            identity = hooks.fingerprint(gui.ORIGIN, account, project[0], project[3], project[1], hooks.enrollment(pub),
                                         pub.control("pause-epoch"), commands)
            self.assertEqual(relay.consent_identity(pub, db, account, project, gui.ORIGIN), (identity, list(hooks.CONFIG)))

    def test_sealed_legacy_cross_session_prompt_retires_after_integrity_check(self):
        self.connect_mock()
        with sender.registry() as db:
            account = sender.sender_id(db)
            project, = db.execute("SELECT " + gui.FIELDS + " FROM projects").fetchall()
        since = int(datetime.now(timezone.utc).timestamp() * 1000)
        with patch.object(relay, "auto_policy", return_value=since):
            self.assertTrue(relay.sync_automatic(project, account, gui.ORIGIN, "fictional", 1, True))

        with sender.workspace(self.root / sender.STATE) as (pub, host), hooks.store(self.root) as db, db:
            stamp = hooks.automatic_stamp(pub)
            chat = hooks.session_label(hooks.project(self.root), "claude", "fictional-session-claude")
            # Simulate the previous hook release creating two sealed items before
            # it knew about this machine notice format; use fictional content only.
            with patch.object(hooks, "cross_session_prompt", return_value=False):
                for reply in ("Legacy auto response", "Second legacy auto response"):
                    hooks.record(db, "claude", chat, {"hook_event_name": hooks.PROMPT, "prompt": CROSS_SESSION},
                                 pub.control("pause-epoch"), hooks.enrollment(pub), stamp)
                    hooks.record(db, "claude", chat, {"hook_event_name": hooks.STOP, "last_assistant_message": reply},
                                 pub.control("pause-epoch"), hooks.enrollment(pub), stamp)
            first, second = [seq for seq, in db.execute("SELECT seq FROM turns ORDER BY seq")]
            db.execute("UPDATE turns SET reply=? WHERE seq=?", ("Changed fictional answer", second))
        self.turn("claude", 1, CROSS_SESSION, "A new machine response")
        mixed_question = CROSS_SESSION + "\nFictional human question"
        self.turn("claude", 2, mixed_question, CROSS_SESSION)
        prefix = "auto-pending/" + stamp + "/"
        with hooks.store(self.root) as db:
            third, = db.execute("SELECT max(seq) FROM turns").fetchone()
            pending = db.execute("SELECT key FROM controls WHERE key GLOB ?", (prefix + "*",)).fetchall()
            self.assertCountEqual(pending, [(prefix + str(seq),) for seq in (first, second, third)])
        info = {"version": 1, "auto_verified": 0}
        drain = relay.ChatDrain(project, account, gui.ORIGIN, "fictional", info, None)
        with drain.local():
            self.assertEqual(drain.prefix, prefix)
        with patch.object(relay, "request") as request:
            drain.send_item(prefix + str(first))
            request.assert_not_called()
            with self.assertRaisesRegex(relay.ChatBlocked, "seal_changed"):
                drain.send_item(prefix + str(second))
            request.assert_not_called()
        with hooks.store(self.root) as db:
            self.assertIsNone(hooks.configured(db, prefix + str(first)))
            self.assertIsNotNone(hooks.configured(db, prefix + str(second)))
            self.assertEqual(db.execute("SELECT question FROM turns WHERE seq=?", (first,)).fetchone(),
                             (CROSS_SESSION,))
        with drain.local() as (pub, host):
            _, payload, digest = relay.exchange(pub, host, account, project, gui.ORIGIN, third, automatic=stamp)
        def request(origin, action, token, data, before):
            self.assertEqual(action, "auto-chat")
            self.assertEqual(data, dict(payload, version=1))
            before()
            return {"item": payload["item"], "digest": digest}
        with patch.object(relay, "request", side_effect=request) as transport, \
                patch.object(relay, "auto_policy", return_value=since):
            drain.send_item(prefix + str(third))
            transport.assert_called_once()
        self.assertEqual(info["auto_verified"], 1)
        self.assertEqual(payload["question"], mixed_question)
        self.assertEqual(payload["answer"], CROSS_SESSION)
        with hooks.store(self.root) as db:
            self.assertIsNone(hooks.configured(db, prefix + str(third)))
            self.assertIsNotNone(hooks.configured(db, prefix + str(second)))

    def test_legacy_manual_cross_session_grant_retires_only_if_exact_and_registered(self):
        self.connect_mock()
        with sender.registry() as db:
            account = sender.sender_id(db)
            project, = db.execute("SELECT " + gui.FIELDS + " FROM projects").fetchall()
        with sender.workspace(self.root / sender.STATE) as (pub, host):
            registration = hooks.enrollment(pub)
            chat = hooks.session_label(hooks.project(self.root), "claude", "fictional-session-claude")
            # Version 23 kept the words of every chat. This one has a manual grant.
            with patch.object(hooks, "cross_session_prompt", return_value=False):
                with hooks.store(self.root) as db, db:
                    now = datetime.now(timezone.utc).isoformat()
                    seq = db.execute("INSERT INTO turns(client,chat,asked,question,answered,reply,epoch) "
                                     "VALUES ('claude',?,?,?,?,?,?)", (chat, now, CROSS_SESSION, now, "Legacy response",
                                                                       pub.control("pause-epoch"))).lastrowid
                    db.execute("INSERT INTO controls VALUES (?,?)", ("registration/" + str(seq), registration))
                grant, _, _ = relay.exchange(pub, host, account, project, gui.ORIGIN, "latest")
            pending = relay.encode(grant)
            pub.set_control(sender.CHAT_GRANT, pending)
            controls_before = dict(pub.db.execute("SELECT key,value FROM controls"))
        seq = grant[0]
        with patch.object(relay, "request") as transport:
            # A changed answer must leave the immutable manual grant pending.
            with hooks.store(self.root) as db, db:
                db.execute("UPDATE turns SET reply=? WHERE seq=?", ("Changed fictional response", seq))
            with self.assertRaises(relay.DeliveryError):
                relay.deliver_exchange(project, account, gui.ORIGIN, "fictional", 1)
            with sender.workspace(self.root / sender.STATE) as (pub, host):
                self.assertEqual(dict(pub.db.execute("SELECT key,value FROM controls")), controls_before)

            # A stale registration must also leave the grant pending, even when
            # the saved question and answer match the original approval.
            with hooks.store(self.root) as db, db:
                db.execute("UPDATE turns SET reply=? WHERE seq=?", ("Legacy response", seq))
                db.execute("UPDATE controls SET value=? WHERE key=?", ("fictional-stale", "registration/" + str(seq)))
            with self.assertRaises(relay.DeliveryError):
                relay.deliver_exchange(project, account, gui.ORIGIN, "fictional", 1)
            with sender.workspace(self.root / sender.STATE) as (pub, host):
                self.assertEqual(dict(pub.db.execute("SELECT key,value FROM controls")), controls_before)

            with hooks.store(self.root) as db, db:
                db.execute("UPDATE controls SET value=? WHERE key=?", (registration, "registration/" + str(seq)))
            self.assertIsNone(relay.deliver_exchange(project, account, gui.ORIGIN, "fictional", 1))
            transport.assert_not_called()
        with sender.workspace(self.root / sender.STATE) as (pub, host):
            controls_before[sender.CHAT_GRANT] = ""
            self.assertEqual(dict(pub.db.execute("SELECT key,value FROM controls")), controls_before)
        self.assertEqual(self.rows(), [("claude", CROSS_SESSION, "Legacy response")])

    def test_remove_retires_all_hooks_preserves_project_and_stops_stale_commands(self):
        for client in hooks.CONFIG:
            self.turn(client, 1, "Keep question", "Keep answer")
        saved = self.rows()
        gui.perform("remove", self.root, expected=lifecycle.snapshot(gui.list_folders()))
        self.assertEqual(gui.list_folders(), [])
        for client, relative in hooks.CONFIG.items():
            self.assertEqual(json.loads((self.root / relative).read_bytes()), self.original_config[client])
        for client in hooks.CONFIG:
            self.turn(client, 2, "After removal", "After removal answer")
        self.assertEqual(self.rows(), saved)
        self.assertEqual(self.instructions.read_text(), "# User instructions\n")
        self.assertEqual(self.source.read_text(), "# User research source\n")
        self.assertTrue((self.root / ".git").is_dir())


if __name__ == "__main__":
    main()
