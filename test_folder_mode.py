"""Off, Summary and Chat. Real hooks, real stores and the real sender, with fictional chats and a fake website."""
from contextlib import closing
import io
import itertools
import json
import os
from pathlib import Path
import pickle
import signal
import sqlite3
import sys
import threading
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import chat_extras
import codex_note
import conversation_hooks as hooks
import folder_mode
import lifecycle_install
import github_sender as sender
import gui_actions as gui
import relay_sender as relay
import test_dual_capture as base

ASK = {"ask": {"waiting": 1}}
PRINT = print


class Request(unittest.TestCase):
    @patch.object(relay.http.client, "HTTPSConnection")
    def test_a_refused_choice_is_not_a_missing_answer(self, connection):
        def ask():
            return relay.request("https://relay.invalid", "folder-choice", "f" * 64, {})
        response = connection.return_value.getresponse.return_value
        response.status, response.read.return_value = 200, b'{"version":2}'
        self.assertEqual(ask(), {"version": 2})
        for status in (403, 404, 409, 429, 500):
            response.status = status
            with self.assertRaises(relay.ChoiceRefused) as refused:
                ask()
            self.assertEqual(refused.exception.status, status)
        connection.return_value.connect.side_effect = OSError
        with self.assertRaises(relay.DeliveryError) as missing:
            ask()
        self.assertNotIsInstance(missing.exception, relay.ChoiceRefused)

    @patch.object(relay.http.client, "HTTPSConnection")
    def test_no_request_can_carry_a_figure(self, connection):
        with self.assertRaises(relay.DeliveryError):
            relay.request("https://relay.invalid", "attachment", "f" * 64, {})
        with self.assertRaises(relay.DeliveryError):
            relay.request("https://relay.invalid", "auto-chat", "f" * 64, {"question": "x" * 98304})
        connection.return_value.request.assert_not_called()


class Website:
    """How the website treats one folder, as far as the desktop client can tell."""

    def __init__(self):
        self.version = self.enabled = 1
        self.minutes, self.since, self.last = 60, 0, 0
        self.choice = None         # mode and minutes that the computer chose
        self.stopped = False       # an administrator stopped the chats
        self.refuse = None         # 404: an older website. 409: the folder is in its trash
        self.offline = False
        self.unwanted = ""         # a chat with this text is refused
        self.log, self.notes, self.chats = [], [], []
        self.meanwhile = lambda: None  # what happens on the computer during an upload

    def request(self, origin, action, token, data, before=None):
        if self.offline:
            raise relay.DeliveryError("Fictional outage")
        if before:
            before()
        self.log.append(action)
        return getattr(self, action.replace("-", "_"))(data)

    def save(self, **settings):
        """An administrator changes the settings of the folder."""
        vars(self).update(settings)
        if "stopped" in settings:
            self.allow(not self.stopped)
        self.version += 1

    def allow(self, chats):
        """Begin or end a period in which chats count. No two begin at the same time."""
        self.last = max(self.last + 1, int(time.time() * 1000))
        self.since = self.last if chats else 0

    def pair_status(self, data):
        self.sender = data["sender"]
        return {"ready": True}

    def enroll(self, data):
        return {"sender": self.sender}

    def connect_project(self, data):
        self.folder, self.choice = {k: data[k] for k in ("project", "workspace")}, None
        return {k: data[k] for k in ("project", "workspace", "discussion")} | {"enabled": self.enabled}

    def settings(self, data):
        return {"sender": self.sender, "routes": [dict(self.folder, version=self.version, enabled=self.enabled,
                                                       detail=1, minutes=self.minutes)]}

    def ack(self, data):
        return {"version": data["version"]}

    def folder_choice(self, data):
        if self.refuse:
            raise relay.ChoiceRefused(self.refuse)
        mode, minutes = asked = data["mode"], data["minutes"]
        if asked != self.choice:
            if data["version"] != self.version:
                raise relay.ChoiceRefused(409)
            if not self.choice or mode != self.choice[0]:
                self.stopped = False
                self.allow(mode == "chat")
            self.choice, self.minutes, self.version = asked, minutes, self.version + 1
        return dict(version=self.version, enabled=self.enabled, minutes=minutes,
                    mode="summary" if mode == "chat" and self.stopped else mode)

    def auto_check(self, data):
        return {"version": self.version, "since": self.since}

    def chat_check(self, data):
        return {"version": self.version, "archive": 0}

    def chat_status(self, data):
        return {"version": self.version}

    def auto_chat(self, data):
        if self.unwanted and self.unwanted in data["question"]:
            raise relay.ChatRejected("invalid_upload")
        self.meanwhile()
        self.chats.append(data["question"])
        keys = ("workspace", "project", "thread", "item", "client", "asked", "answered", "question", "answer")
        return {"item": data["item"], "digest": relay.chat_payload(*(data[k] for k in keys))[1]}

    def upload(self, data):
        self.meanwhile()
        content = data["content"].encode()
        self.notes.append(json.loads(content)["fields"]["finding"])
        return {"sha": relay.blob_id(content), "path": data["path"]}


class Bar(base.DualCapture):
    """Shares the fixture of the capture tests, not their cases. The folder is on Summary and not connected."""

    def setUp(self):
        super().setUp()
        self.addCleanup(os.umask, os.umask(0o077))
        self.site, keys = Website(), {}

        def keyring(origin, account, fingerprint, save=None):
            if save is not None:
                keys[fingerprint] = save
            return keys[fingerprint]
        for replaced in (patch.object(relay, "request", lambda *args: self.site.request(*args)),
                         patch.object(relay, "keyring", keyring), patch("desktop_jobs.check_sender"),
                         patch("project_timer.ensure_sender"), patch("builtins.print")):
            replaced.start()
            self.addCleanup(replaced.stop)

    def emit(self, client, event, number, text):
        """The installed hook, in this process."""
        body = {"hook_event_name": event, "session_id": "fictional-session-" + client, "cwd": str(self.root),
                "prompt" if event == hooks.PROMPT else "last_assistant_message": text}
        if client == "codex":
            body["turn_id"] = f"fictional-turn-{number}"
        command = self.commands[client][event]
        with patch.object(sys, "argv", command[3:]), \
                patch.object(sys, "stdin", Mock(buffer=io.BytesIO(json.dumps(body).encode()))):
            hooks.receive(*command[-2:])

    def note(self, finding):
        fields = dict.fromkeys(("question", "idea", "method", "evidence", "limits", "next"), "Fictional")
        with sender.workspace(self.root / sender.STATE, lock_timeout=3) as (pub, host):
            codex_note.capture(pub, host, "result", None, io.BytesIO(json.dumps(
                dict(fields, title=finding, finding=finding)).encode()), codex_note._now())

    def act(self, action, **opts):
        return gui.perform(action, self.root, **opts)

    def bar(self, mode, waiting=None):
        return self.act("mode", mode=mode, waiting=waiting)

    def refused(self, words, action, **opts):
        with self.assertRaisesRegex(gui.GuiError, words):
            self.act(action, **opts)

    def connect(self, mode="summary", pairing=lambda _: None, cancel=None):
        self.act("connect", origin=gui.ORIGIN, pairing=pairing, cancel=cancel or threading.Event())
        if mode == "chat":
            self.assertEqual(self.bar("chat"), "Chat is on")

    def check(self, due=True):
        """One check of the background job."""
        with sender.registry() as db:
            scope = gui.ORIGIN, sender.sender_id(db), *db.execute("SELECT alias,origin FROM projects").fetchone()
            if due:
                db.execute("UPDATE relay_schedule SET last_pass=1")
                if relay.table_exists(db, "relay_chat_schedule"):
                    db.execute("UPDATE relay_chat_schedule SET last_pass=1")
        self.site.log.clear()
        return relay.send_once(scope=scope)["Fictional"]

    def shown(self, *fields):
        row, = gui.list_folders()
        return tuple(row[field] for field in fields)

    def words(self):
        """The questions and replies that this computer still holds."""
        return [text for _, *texts in self.rows() for text in texts if text]

    def on_disk(self, text):
        return [path.name for path in (self.root / ".project-monitor").rglob("*")
                if path.is_file() and text.encode() in path.read_bytes()]

    def controls(self):
        with sender.workspace(self.root / sender.STATE) as (pub, host):
            return dict(pub.db.execute("SELECT key,value FROM controls"))

    # The bar

    def test_a_new_folder_is_off_before_its_hooks_are_set(self):
        seen = []
        with patch.object(gui, "activate", side_effect=lambda root, clients: seen.append(folder_mode.peek(root))):
            gui.perform("add", self.other, alias="Other", clients="claude")
        self.assertEqual(seen, [dict(mode="off", pending="", minutes=60, site="")])
        row = next(row for row in gui.list_folders() if row["path"] == str(self.other))
        self.assertEqual((row["name"], row["mode"], row["modes"]), ("unselected project", "off", ["off", "summary"]))

    def test_what_each_mode_keeps_and_sends(self):
        self.connect()
        self.bar("off")
        self.turn("claude", 1, "While it is off", "Unheard")
        self.assertEqual(self.rows(), [])
        self.bar("summary")
        self.emit("claude", hooks.PROMPT, 2, "Words on Summary")
        self.assertEqual(self.on_disk("on Summary"), [])
        self.emit("claude", hooks.STOP, 2, "Reply on Summary")
        self.assertEqual((self.rows(), self.on_disk("on Summary")), ([("claude", "", None)], []))
        self.assertEqual(self.bar("chat"), "Chat is on")
        self.turn("claude", 3, "Words on Chat", "Reply on Chat")
        self.assertEqual(self.words(), ["Words on Chat", "Reply on Chat"])
        self.check()
        self.assertEqual((self.site.chats, self.words()), (["Words on Chat"], []))
        self.assertEqual(self.on_disk("on Chat"), [])
        with hooks.store(self.root) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM turns WHERE asked<answered").fetchone(), (2,))

    def test_leaving_chat_asks_what_happens_to_the_chats_that_wait(self):
        self.connect("chat")
        self.turn("claude", 1, "Waits", "Its reply")
        before = gui.list_folders()
        self.assertEqual(self.bar("summary"), ASK)
        self.assertEqual(gui.list_folders(), before)
        self.site.offline = True
        self.refused("The folder stays on Chat", "mode", mode="summary", waiting="send")
        self.assertEqual(gui.list_folders(), before)
        # Off ends the recording before the question is answered.
        self.assertEqual(self.bar("off"), ASK)
        self.turn("claude", 2, "After Off", "Unheard")
        self.act("interval", minutes=15)
        self.assertEqual(self.shown("mode", "waiting", "minutes"), ("off", 1, 15))
        self.assertEqual(self.words(), ["Waits", "Its reply"])
        self.refused("The folder stays off", "mode", mode="summary", waiting="send")
        self.assertEqual(self.shown("mode", "waiting"), ("off", 1))
        self.refused("The folder stays off", "mode", mode="off", waiting="send")
        self.assertEqual(self.shown("mode", "waiting"), ("off", 1))
        self.turn("claude", 2, "Still off", "Unheard")
        self.assertEqual(self.words(), ["Waits", "Its reply"])
        self.site.offline = False
        self.assertEqual(self.bar("off", "send"), "The folder is off")
        self.assertEqual((self.site.chats, self.site.choice, self.words()), (["Waits"], ("off", 15), []))
        self.bar("chat")
        self.turn("claude", 3, "Is deleted", "Its reply")
        self.assertEqual(self.bar("off"), ASK)
        self.assertEqual(self.bar("off", "delete"), "The folder is off")
        self.check()
        self.assertEqual((self.site.chats, self.on_disk("Is deleted")), (["Waits"], []))

    def test_off_does_not_wait_for_the_sender(self):
        self.connect("chat")
        with sender.registry(), patch.object(sender, "WAIT", 0):
            start = time.monotonic()
            self.assertEqual(self.bar("off"), "The folder is off")
            self.assertLess(time.monotonic() - start, 3)
            self.assertEqual(self.shown("mode", "site"), ("off", "unsent"))
            self.turn("claude", 1, "After Off", "Unheard")
        self.assertEqual((self.rows(), self.site.choice), ([], ("chat", 60)))
        self.check()
        self.assertEqual((self.site.log, self.site.choice), (["folder-choice"], ("off", 60)))
        self.assertEqual(self.check(), {"sharing_stopped": True})
        self.assertEqual(self.site.log, [])

    def test_a_chat_on_its_way_arrives_when_recording_ends(self):
        self.connect("chat")
        for number in (1, 2):
            self.turn("claude", number, f"Question {number}", "Its reply")
        answers = []
        self.site.meanwhile = lambda: answers.append(self.bar("off"))
        self.check()
        self.assertEqual((answers, self.site.chats), ([{"ask": {"waiting": 2}}], ["Question 1"]))
        self.assertEqual(self.shown("mode", "waiting"), ("off", 1))
        self.assertEqual(self.words(), ["Question 2", "Its reply"])
        self.site.meanwhile = lambda: None
        self.assertEqual(self.bar("off", "send"), "The folder is off")
        self.assertEqual((self.site.chats, self.words()), (["Question 1", "Question 2"], []))

    def test_a_private_question_keeps_its_reply_here_after_a_break(self):
        def off():
            self.bar("off")
            self.bar("chat")

        def apps():
            self.act("apps", clients="codex")
            self.act("apps", clients="claude,codex")
        self.connect("chat")
        for number, pause in enumerate((off, apps)):
            with self.subTest(pause.__name__):
                self.emit("claude", hooks.PROMPT, 1, "[private] A fictional letter")
                pause()
                self.assertEqual(self.shown("mode", "pending"), ("chat", ""))
                self.turn("claude", 2, "Make it shorter", "The fictional letter")
                self.turn("claude", 3, f"Another matter {number}", "Its reply")
                self.check()
        self.assertEqual(self.site.chats, ["Another matter 0", "Another matter 1"])

    def test_the_words_of_an_open_question_go_with_their_consent(self):
        self.connect("chat")
        for name, end, answered in (("summary", lambda: self.bar("summary"), True), ("off", lambda: self.bar("off"), False),
                                    ("apps", lambda: self.act("apps", clients="codex"), False)):
            with self.subTest(name):
                self.emit("claude", hooks.PROMPT, 1, "Not answered yet")
                self.assertEqual(self.words(), ["Not answered yet"])
                end()
                self.assertEqual(self.on_disk("Not answered yet"), [])
                self.act("apps", clients="claude,codex")
                self.bar("chat")
                self.emit("claude", hooks.STOP, 1, "A late reply")
                with hooks.store(self.root) as db:
                    last, = db.execute("SELECT answered FROM turns ORDER BY seq DESC LIMIT 1").fetchone()
                self.assertEqual((bool(last), self.words()), (answered, []))
        # Off was asked and Chat chosen again. The consent goes on, but the reply was not heard.
        self.turn("claude", 2, "Waits", "Its reply")
        self.emit("claude", hooks.PROMPT, 3, "Not answered yet")
        self.assertEqual(self.bar("off"), ASK)
        self.assertEqual(self.bar("chat"), "Chat is on")
        self.assertEqual(self.words(), ["Waits", "Its reply"])
        self.check()
        self.assertEqual(self.site.chats, ["Waits"])

    def killed(self, step, action):
        """Run the action in a process that is killed right before its n-th save. False if it ended before that."""
        if not hasattr(os, "fork"):
            self.skipTest("Needs a second process that can be killed")
        website, heard = self.home / "website", self.site.folder_choice
        website.unlink(missing_ok=True)
        child = os.fork()
        if not child:
            saves, connect = itertools.count(1), sqlite3.connect

            def count(sql):
                if sql == "COMMIT" and next(saves) == step:
                    os.kill(os.getpid(), signal.SIGKILL)

            def counted(*args, **options):
                db = connect(*args, **options)
                db.set_trace_callback(count)
                return db

            def hear(data):
                answer = heard(data)
                website.write_bytes(pickle.dumps((self.site.choice, self.site.version, self.site.since)))
                return answer
            try:
                sqlite3.connect, self.site.folder_choice = counted, hear
                action()
            finally:
                os._exit(0)
        ended = os.WIFSIGNALED(os.waitpid(child, 0)[1])
        if website.exists():  # what it had told the website before
            self.site.choice, self.site.version, self.site.since = pickle.loads(website.read_bytes())
        return ended

    def switches(self):
        """Everything that a change can leave half done."""
        with folder_mode.look(self.root) as (now, pub), hooks.store(self.root) as db:
            waiting, *_ = now.texts(pub, db)
            return (now.mode, now.choice["mode"], now.consented, pub.control("paused"), pub.control(sender.REGISTRATION),
                    len(waiting), db.execute("SELECT question,reply,answered IS NULL FROM turns").fetchall())

    def cut_off(self, first):
        """End the program at every save of a change. The folder has the old mode or the new one, and a second
        choice finishes what is left."""
        self.connect()
        files = [*(self.root / ".project-monitor").rglob("*.sqlite"),
                 *(self.home / ".project-monitor-sender").glob("*.sqlite")]
        for mode in folder_mode.MODES:
            if mode == first:
                continue
            self.bar(first, "delete")
            if first == "chat":
                self.turn("claude", 1, "Waits", "Its reply")
            self.emit("claude", hooks.PROMPT, 2, "Not answered yet")
            before, saved, website = self.switches(), [(file, file.read_bytes()) for file in files], dict(vars(self.site))
            self.bar(mode, "delete")
            after, outcomes = self.switches(), set()
            for step in itertools.count(1):
                for file, content in saved:
                    file.write_bytes(content)
                vars(self.site).update(website)
                if not self.killed(step, lambda: self.bar(mode, "delete")):
                    break
                with self.subTest(mode=mode, step=step):
                    found = self.switches()
                    self.assertIn(found, (before, after))
                    outcomes.add(found == after)
                    self.bar(mode, "delete")
                    self.assertEqual(self.switches(), after)
                    self.assertEqual(folder_mode.peek(self.root), dict(mode=mode, pending="", minutes=60, site=""))
                    self.assertEqual(self.site.choice, (mode, 60))
            self.assertEqual(outcomes, {False, True})

    def test_a_change_from_off_that_was_cut_off(self):
        self.cut_off("off")

    def test_a_change_from_summary_that_was_cut_off(self):
        self.cut_off("summary")

    def test_a_change_from_chat_that_was_cut_off(self):
        self.cut_off("chat")

    # The website

    def test_the_website_hears_a_choice_once(self):
        self.connect()
        self.site.log.clear()
        self.assertEqual(self.bar("chat"), "Chat is on")
        self.assertEqual((self.site.log, self.site.choice), (["folder-choice", "auto-check"], ("chat", 60)))
        self.check()
        self.assertNotIn("folder-choice", self.site.log)
        self.site.offline = True
        self.assertEqual(self.act("interval", minutes=15), "Every 15 minutes")
        self.assertEqual(self.bar("summary"), "Summary is on")
        self.assertEqual(self.shown("mode", "minutes", "site"), ("summary", 15, "unsent"))
        self.site.offline = False
        self.check()
        self.assertEqual((self.site.choice, *self.shown("site")), (("summary", 15), ""))

    def test_newer_settings_on_the_website_are_read_once(self):
        self.connect()
        self.site.save(minutes=30)
        self.site.log.clear()
        self.assertEqual(self.bar("chat"), "Chat is on")
        self.assertEqual(self.site.log, ["folder-choice", "settings", "folder-choice", "auto-check"])
        # A folder in the trash of the website refuses every time.
        self.site.refuse = 409
        self.site.log.clear()
        self.assertEqual(self.bar("summary"), "Summary is on")
        self.assertEqual(self.site.log, ["folder-choice", "settings", "folder-choice"])
        self.assertEqual(self.shown("mode", "site"), ("summary", "unsent"))
        self.check()
        self.assertEqual(self.site.log.count("folder-choice"), 2)
        self.site.refuse = None
        self.check()
        self.assertEqual((self.site.choice, *self.shown("site")), (("summary", 60), ""))

    def test_a_refusal_for_one_folder_does_not_hold_back_the_others(self):
        self.connect()
        gui.perform("add", self.other, alias="Other", clients="claude")
        gui.perform("connect", self.other, origin=gui.ORIGIN, pairing=lambda _: None, cancel=threading.Event())
        self.site.offline = True
        self.bar("off")
        gui.perform("mode", self.other, mode="summary")
        self.site.offline = False
        asked = []

        def folder_choice(data, others=self.site.folder_choice):
            asked.append(data["project"])
            if data["project"] == "Fictional":
                raise relay.ChoiceRefused(403)
            return others(data)
        self.site.folder_choice = folder_choice
        relay.send_once()
        self.assertEqual(([(row["name"], row["mode"], row["site"]) for row in gui.list_folders()], asked),
                         ([(self.root.name, "off", "unsent"), (self.other.name, "summary", "")], ["Fictional", "Other"]))

    def test_an_older_website_is_asked_once_an_hour(self):
        self.connect()
        self.site.refuse = 404
        self.site.save(stopped=False)
        self.assertEqual(self.bar("chat"), "Chat waits for the website")
        self.assertEqual(self.shown("mode", "pending", "site"), ("chat", "website", "unknown"))
        self.act("interval", minutes=15)
        self.check()
        self.assertEqual(self.shown("mode", "pending", "site"), ("chat", "", "unknown"))
        self.assertNotIn("folder-choice", self.site.log)
        # The interval of this computer counts, also where the website has another one.
        self.note("Every quarter of an hour")
        for minutes, sent in ((14, []), (16, ["Every quarter of an hour"])):
            with sender.registry() as db:
                db.execute("UPDATE relay_schedule SET last_pass=?", (int(time.time()) - 60 * minutes,))
            self.check(due=False)
            self.assertEqual((self.site.notes, self.site.minutes), (sent, 60))
        self.site.refuse = None
        with patch.object(time, "time", return_value=time.time() + 3601):
            self.check()
        self.assertEqual((self.site.choice, *self.shown("site")), (("chat", 15), ""))

    def test_the_website_can_stop_the_chats_and_pause_the_folder(self):
        self.connect("chat")
        self.turn("claude", 1, "Waits", "Its reply")
        self.site.save(stopped=True)
        self.check()
        self.check()
        self.assertEqual(self.shown("mode", "pending", "site"), ("chat", "website", "lowered"))
        self.turn("claude", 2, "While chats are stopped", "Its reply")
        self.assertEqual(self.words(), ["Waits", "Its reply"])
        self.site.save(stopped=False)
        self.check()
        self.assertEqual(self.shown("mode", "pending", "site", "waiting"), ("chat", "", "", 1))
        # The chat that waited is never sent under a later permission. A person decides about it.
        self.check()
        self.assertEqual(self.site.chats, [])
        self.refused("Choose Summary first", "apps", clients="claude")
        self.assertEqual(self.bar("summary"), ASK)
        self.assertEqual(self.bar("summary", "delete"), "Summary is on")
        self.assertEqual(self.words(), [])
        self.site.save(enabled=0)
        self.check()
        self.assertEqual(self.shown("mode", "site"), ("summary", "paused"))
        self.assertEqual(self.bar("chat"), "Paused on the website")

    def test_a_choice_made_while_the_website_answers_counts(self):
        self.connect()

        def answer(data, before=self.site.folder_choice):
            self.site.folder_choice = before
            with patch.object(folder_mode, "announce"):
                self.bar("off")
                self.act("interval", minutes=15)
            return before(data)
        self.site.folder_choice = answer
        self.bar("chat")
        self.assertEqual((self.site.choice, *self.shown("mode", "minutes", "site")), (("chat", 60), "off", 15, "unsent"))
        self.check()
        self.assertEqual((self.site.choice, *self.shown("mode", "minutes", "site")), (("off", 15), "off", 15, ""))

    def test_connect_tells_the_choice_again(self):
        self.connect("chat")
        self.connect()
        self.assertEqual((self.site.choice, *self.shown("mode", "pending", "site")), (("chat", 60), "chat", "", ""))

    def test_a_folder_from_version_23(self):
        def as_before(**changed):
            """The switches that the earlier version left, without the keys that it did not know."""
            with sender.workspace(self.root / sender.STATE) as (pub, host), pub.db:
                pub.db.executemany("DELETE FROM controls WHERE key=?",
                                   [(sender.CHOICE,), (sender.SEEN,), (sender.STAMPS,)])
                folder_mode.Switches(pub.db).set(changed)
        self.connect("chat")
        as_before()
        self.assertEqual(self.shown("mode", "pending", "minutes", "site"), ("chat", "", 60, ""))
        self.site.save(minutes=30)
        self.check()
        self.assertEqual((self.shown("mode", "minutes"), self.site.log.count("folder-choice")), (("chat", 30), 0))
        # Its bar was never moved. A question about chats that is not answered yet does not end their consent.
        self.turn("claude", 1, "Waits", "Its reply")
        self.assertEqual(self.bar("off"), ASK)
        self.act("interval", minutes=60)
        self.assertEqual(self.shown("mode", "waiting", "old_text"), ("off", 1, 0))
        self.assertEqual(self.bar("chat"), "Chat is on")
        self.check()
        self.assertEqual(self.site.chats, ["Waits"])
        # An administrator had stopped the chats. Neither the upgrade nor an interval turns them on again.
        self.site.save(stopped=True)
        self.site.choice = None
        as_before(**{sender.AUTO_WINDOW: ""})
        self.assertEqual(self.shown("mode", "pending"), ("summary", ""))
        self.act("interval", minutes=15)
        self.assertEqual((self.site.choice, *self.shown("mode")), (("summary", 15), "summary"))
        self.assertEqual(self.bar("chat"), "Chat is on")
        self.assertEqual(self.site.choice, ("chat", 15))

    def test_the_interval_has_limits(self):
        for minutes in (4, 10081, 60.0, "60", True, None):
            self.refused("5 minutes to 7 days", "interval", minutes=minutes)
        self.assertEqual(self.act("interval", minutes=10080), "Every 10080 minutes")
        self.assertEqual(self.shown("minutes", "mode", "site"), (10080, "summary", ""))

    # What a person can do

    def test_a_figure_queued_by_version_23_is_dropped_and_never_sent(self):
        def status(choice):
            with patch.object(sys, "stdout", io.StringIO()) as out, patch("builtins.print", PRINT):
                chat_extras.review(self.root, choice)
            return json.loads(out.getvalue())

        def queue():
            with sender.workspace(self.root / sender.STATE) as (pub, _):
                pub.set_control(sender.EXTRA_GRANT, json.dumps([[1, "scope"], {"png": "fictional"}, "digest"]))
        self.connect("chat")
        queue()
        self.assertEqual(status("status"), dict(project="Fictional", queued=True, verified_count=0))
        self.assertFalse(status("cancel")["queued"])
        queue()
        with self.assertRaises(relay.DeliveryError):
            chat_extras.review(self.root, "latest")
        self.turn("claude", 1, "Goes to the website", "Its reply")
        self.assertNotIn("unconfirmed", self.check())
        self.assertEqual((self.site.chats, status("status")["queued"]), (["Goes to the website"], False))
        self.assertNotIn("attachment", self.site.log)

    def test_send_now(self):
        self.refused("Connect this folder first", "send_now")
        self.connect()
        self.note("The bridge held")
        self.assertEqual(self.act("send_now"), "Sent 1 note")
        self.assertEqual(self.act("send_now"), "Nothing to send")
        self.bar("chat")
        for number in (1, 2):
            self.turn("claude", number, f"Question {number}", "Its reply")
        self.note("The bridge fell")
        self.site.offline = True
        self.refused("Could not send", "send_now")
        self.site.offline = False
        self.assertEqual(self.act("send_now"), "Sent 1 note and 2 chats")
        self.assertEqual((self.site.notes, self.site.chats),
                         (["The bridge held", "The bridge fell"], ["Question 1", "Question 2"]))
        with sender.registry(), patch.object(sender, "WAIT", 0):
            self.refused("The sender is busy", "send_now")
        self.site.save(enabled=0)
        self.refused("Paused on the website", "send_now")
        self.bar("off")
        self.refused("The folder is off", "send_now")

    def test_old_words_are_deleted_only_on_request(self):
        self.connect("chat")
        self.site.unwanted = "Unwanted"
        self.turn("claude", 1, "Unwanted", "Set aside")
        self.check()
        self.turn("claude", 2, "Waits", "Its reply")
        with hooks.store(self.root) as db, db:
            for text in ("Old question one", "Old question two", "Sent by hand"):
                db.execute("INSERT INTO turns(client,chat,asked,question,answered,reply) VALUES ('claude','x',?,?,?,?)",
                           ("2026-12-20T00:00:00+00:00", text, "2026-12-20T00:01:00+00:00", "Old reply"))
            by_hand, = db.execute("SELECT max(seq) FROM turns").fetchone()
        with closing(sqlite3.connect(self.root / hooks.DB)) as db:  # an earlier version left copies in freed pages
            db.execute("PRAGMA secure_delete=OFF")
            # Two saves: words that come and go within one save may never reach the disk.
            with db:
                db.execute("INSERT INTO controls VALUES ('fictional',?)", ("Old question in a freed page. " * 300,))
            with db:
                db.execute("DELETE FROM controls WHERE key='fictional'")
        self.assertEqual(self.on_disk("in a freed page"), ["conversations.sqlite"])
        with sender.workspace(self.root / sender.STATE) as (pub, host):
            pub.set_control(sender.CHAT_GRANT, json.dumps([by_hand, "fictional"]))
        self.assertEqual(self.shown("waiting", "old_text"), (1, 2))
        self.refused("The number changed", "clear_text", count=3)
        self.assertEqual(self.act("clear_text", count=2), "Deleted 2 old texts")
        self.assertEqual(self.words(), ["Unwanted", "Set aside", "Waits", "Its reply", "Sent by hand", "Old reply"])
        self.assertEqual((self.on_disk("Old question"), len(self.rows())), ([], 5))
        self.assertEqual(self.shown("waiting", "old_text"), (1, 0))

    def test_other_apps_keep_the_mode(self):
        for mode in ("off", "summary", "chat"):
            with self.subTest(mode):
                if mode == "chat":
                    self.connect()
                self.bar(mode)
                self.assertEqual(self.act("apps", clients="codex"), "Done")
                self.assertEqual(self.shown("mode", "pending", "clients"), (mode, "", "codex"))
                self.act("apps", clients="claude,codex")
                self.assertEqual(self.shown("mode", "pending", "clients"), (mode, "", "claude,codex"))
        self.turn("codex", 1, "Waits", "Its reply")
        self.refused("Use Send now first", "apps", clients="claude")
        self.act("send_now")
        self.assertEqual(self.act("apps", clients="claude"), "Done")
        self.assertEqual(self.site.chats, ["Waits"])

    def test_settings_that_an_app_is_writing_do_not_end_a_consent(self):
        self.connect("chat")
        self.turn("claude", 1, "Waits", "Its reply")
        settings = self.root / hooks.CONFIG["claude"]
        content = settings.read_bytes()
        for damaged, issue in ((content[:40], "The settings of an app cannot be read"),
                               (b"{}", "A hook is missing. Check the recording apps.")):
            settings.write_bytes(damaged)
            self.assertEqual(self.shown("mode", "waiting", "issue"), ("chat", 1, issue))
            self.assertEqual(folder_mode.peek(self.root)["mode"], "chat")
            self.check()
            self.assertNotIn("folder-choice", self.site.log)
            self.refused("A hook is missing", "mode", mode="chat")
        settings.write_bytes(content)
        self.check()
        self.assertEqual((self.site.chats, *self.shown("mode", "pending", "issue")), (["Waits"], "chat", "", ""))

    def test_the_live_view_waits_for_nobody(self):
        self.connect("chat")
        shown = dict(mode="chat", pending="", minutes=60, site="")
        with sender.registry(), sender.workspace(self.root / sender.STATE):
            self.assertEqual(folder_mode.peek(self.root), shown)
        with closing(sqlite3.connect(self.root / sender.STATE / "publisher.sqlite")) as db:
            db.execute("BEGIN EXCLUSIVE")
            start = time.monotonic()
            self.assertIsNone(folder_mode.peek(self.root))
            self.assertLess(time.monotonic() - start, 1)
        self.assertIsNone(folder_mode.peek(self.home / "missing"))

    # Notes

    def test_messages_are_recorded_while_a_note_uploads(self):
        self.connect("chat")
        self.note("A slow upload")
        self.site.meanwhile = lambda: self.turn("claude", 1, "During the upload", "Its reply")
        self.assertEqual(self.check()["verified"], 1)
        self.assertEqual(self.words(), ["During the upload", "Its reply"])

    def test_off_stops_the_notes_that_wait(self):
        self.connect()
        for finding in ("First", "Second"):
            self.note(finding)

        def off():
            with patch.object(folder_mode, "announce"):
                self.bar("off")
        self.site.meanwhile = off
        self.check()
        self.assertEqual(len(self.site.notes), 1)
        self.site.meanwhile = lambda: None
        self.bar("summary")
        self.check()
        self.assertEqual(sorted(set(self.site.notes)), ["First", "Second"])

    def test_notes_from_before_a_connection_stay_here(self):
        self.note("Before")
        cancel = threading.Event()
        with self.assertRaisesRegex(gui.GuiError, "Connection cancelled"):
            self.connect(pairing=lambda _: cancel.set(), cancel=cancel)
        self.note("Between")
        self.connect()
        self.note("After")
        self.check()
        self.assertEqual(self.site.notes, ["After"])

    def test_a_note_that_was_cut_off_is_finished(self):
        def notes():
            with sender.workspace(self.root / sender.STATE) as (pub, host):
                return pub.db.execute("SELECT count(*),coalesce(sum(accepted=0),0) FROM queue").fetchone()
        self.connect()
        cut = set()
        for step in itertools.count(1):
            ended = self.killed(step, lambda: self.note(f"Cut off {step}"))
            saved, unfinished = notes()
            by_message = bool(step % 2)  # otherwise the next check finishes it
            if unfinished:
                cut.add(by_message)
            if by_message:
                self.turn("claude", step, "Is recorded all the same", "Its reply")
                self.assertEqual((len(self.rows()), *notes()), (step // 2 + 1, saved, 0), step)
            self.check()
            self.assertEqual((len(self.site.notes), len(set(self.site.notes)), *notes()), (saved, saved, saved, 0), step)
            if not ended:
                break
        self.assertEqual((cut, self.site.notes[-1]), ({False, True}, f"Cut off {step}"))

    def test_a_note_that_cannot_be_finished_is_shown(self):
        self.connect()
        with patch.object(codex_note, "record_draft", lambda pub, host, day, entry, now: pub.capture(day, entry, now)), \
                self.assertRaises(ValueError):
            self.note("Cut off")
        lock = self.root / sender.STATE / "entries.git/index.lock"
        lock.touch()
        self.emit("claude", hooks.PROMPT, 1, "Is recorded all the same")
        self.assertEqual((len(self.rows()), *self.shown("issue")), (1, "A note was not saved"))
        self.check()
        self.assertEqual(self.site.notes, [])
        os.utime(lock, (1, 1))
        self.assertEqual(self.shown("issue"), ("",))
        self.check()
        self.assertEqual(self.site.notes, ["Cut off"])

    # Found in a review of version 24. Each of these failed before its fix.

    def test_no_copy_of_deleted_words_stays(self):
        """Version 23 deleted without overwriting, and SQLite leaves copies of moved rows in the gaps of its pages."""
        self.connect("chat")
        with closing(sqlite3.connect(self.root / hooks.DB)) as db:
            db.execute("PRAGMA secure_delete=OFF")
            with db:
                # Version 23 does not know the mark. It was put back for a while, and this one is from before.
                db.execute("INSERT OR REPLACE INTO controls VALUES ('clean/v1','an earlier version')")
            for words in (["An old question " * 40] * 5, [""] * 5):
                with db:
                    db.execute("DELETE FROM turns WHERE chat='old'")
                    db.executemany("INSERT INTO turns(client,chat,asked,question,answered) VALUES ('claude','old','',?,'')",
                                   [(text,) for text in words])
        self.assertEqual(self.on_disk("An old question"), ["conversations.sqlite"])
        self.check()
        self.assertEqual(self.on_disk("An old question"), [])
        # A deletion that was cut off before the file was written anew
        self.turn("claude", 1, "Is deleted", "Its reply")
        with patch.object(hooks, "sweep"):
            self.assertEqual(self.bar("summary", "delete"), "Summary is on")
        with hooks.store(self.root) as db:
            self.assertIsNone(hooks.configured(db, hooks.CLEAN))
        self.check()
        with hooks.store(self.root) as db:
            self.assertEqual(hooks.configured(db, hooks.CLEAN), Path(hooks.__file__).resolve().parent.name)

    def test_no_words_are_kept_when_the_bar_does_not_show_chat(self):
        self.connect("chat")
        self.bar("summary")
        self.turn("claude", 1, "Before the next check", "Its reply")
        self.assertEqual(self.words(), [])
        # Recording was paused and started again outside the window, as in version 23.
        self.bar("chat")
        for paused in (True, False):
            with sender.workspace(self.root / sender.STATE, allow_unbound=True) as (pub, host):
                pub.pause(paused)
        self.assertEqual(self.shown("mode"), ("summary",))
        self.turn("claude", 2, "After a pause", "Its reply")
        self.assertEqual(self.words(), [])
        # A change of the apps was cut off before the new consent.
        self.bar("chat")
        with patch.object(folder_mode, "change", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.act("apps", clients="claude")
        self.turn("claude", 3, "After other apps", "Its reply")
        self.assertEqual(self.words(), [])

    def test_the_words_of_an_open_question_go_when_an_app_is_added(self):
        self.connect()
        self.act("apps", clients="claude")
        self.bar("chat")
        self.emit("claude", hooks.PROMPT, 1, "Not answered yet")
        self.act("apps", clients="claude,codex")
        self.assertEqual((self.shown("mode"), self.on_disk("Not answered yet")), (("chat",), []))

    def test_a_consent_of_version_23_that_is_not_confirmed_waits_for_a_person(self):
        self.connect("chat")

        def from_23(**controls):
            self.site.choice = None
            with sender.workspace(self.root / sender.STATE) as (pub, host), pub.db:
                pub.db.executemany("DELETE FROM controls WHERE key=?", [(sender.CHOICE,), (sender.SEEN,), (sender.STAMPS,)])
                folder_mode.Switches(pub.db).set(controls)

        def an_administrator_allows_chats():
            self.site.save(stopped=False)
            self.check()
            self.assertEqual(self.shown("mode", "pending"), ("summary", ""))
            self.turn("claude", 1, "Nobody moved the bar", "Its reply")
            self.check()
            self.assertEqual((self.words(), self.site.chats), ([], []))
            self.assertEqual(self.bar("chat"), "Chat is on")

        self.site.save(stopped=True)
        from_23(**{sender.AUTO_WINDOW: ""})
        an_administrator_allows_chats()
        # The website had confirmed this one. It goes on after the upgrade, until an administrator stops it.
        self.check()
        from_23()
        self.check()
        self.assertEqual(self.shown("mode", "pending"), ("chat", ""))
        self.site.save(stopped=True)
        self.check()
        an_administrator_allows_chats()

    def test_off_during_a_check_sends_no_confirmation(self):
        self.connect()

        def settings(data, answer=self.site.settings):
            with patch.object(sender, "WAIT", 0):       # the website hears it later
                self.assertEqual(self.bar("off"), "The folder is off")
            self.site.log.append("off")
            return answer(data)
        self.site.settings = settings
        self.check()
        self.assertNotIn("ack", self.site.log[self.site.log.index("off"):])

    def test_off_counts_while_the_window_works_on_an_earlier_click(self):
        self.connect()
        folder_mode.halt(self.root)
        self.addCleanup(folder_mode.HALTED.clear)
        self.assertEqual(self.bar("chat"), "The folder is off")
        self.assertEqual(self.bar("off"), "The folder is off")
        folder_mode.HALTED.clear()          # the next click
        self.assertEqual(self.bar("chat"), "Chat is on")

    def test_off_ends_the_sending_of_the_last_chats(self):
        """Send first on the way to Summary, on a slow website. Then Off."""
        self.connect("chat")
        for n in range(1, 5):
            self.turn("claude", n, f"Question {n}", "Its reply")
        self.addCleanup(folder_mode.HALTED.clear)
        self.site.meanwhile = lambda: self.site.chats == ["Question 1"] and folder_mode.halt(self.root)
        self.assertEqual(self.bar("summary", "send"), "The folder is off")
        self.assertEqual(self.site.chats, ["Question 1", "Question 2"])     # the second was on its way
        self.assertEqual(self.shown("mode", "waiting"), ("off", 2))
        self.site.meanwhile = lambda: None
        folder_mode.HALTED.clear()          # the next click
        self.bar("off", "send")
        self.assertEqual(self.site.chats, [f"Question {n}" for n in range(1, 5)])       # each of them once
        self.assertEqual(self.shown("mode", "waiting"), ("off", 0))

    def test_off_is_complete_when_the_window_closes_before_its_turn(self):
        self.connect("chat")
        self.emit("claude", hooks.PROMPT, 1, "An open question")
        self.addCleanup(folder_mode.HALTED.clear)
        folder_mode.halt(self.root)
        self.assertEqual((self.on_disk("An open question"), self.shown("mode", "waiting")), ([], ("off", 0)))
        self.check()
        self.assertEqual(self.site.choice, ("off", 60))
        folder_mode.HALTED.clear()
        self.bar("chat")
        self.turn("claude", 2, "Waits", "Its reply")
        folder_mode.halt(self.root)         # a chat that waits is neither sent nor deleted without an answer
        self.check()
        self.assertEqual((self.shown("mode", "waiting"), self.site.chats), (("off", 1), []))
        self.assertEqual(self.bar("off"), {"ask": {"waiting": 1}})

    def test_the_file_is_written_anew_after_every_installation(self):
        """The installed program lies in the folder runtime in every version, so that name says nothing."""
        self.connect("chat")
        place = self.home / "runtime"
        place.mkdir()
        with patch.object(hooks, "__file__", str(place / "conversation_hooks.py")):
            self.assertEqual(hooks.installation(), "runtime")
        for number in ("first", "second"):      # version 24, then 23 for a while, then 24 again
            (place / lifecycle_install.RECEIPT).write_text(json.dumps({"instance": number}))
            with closing(sqlite3.connect(self.root / hooks.DB)) as db:
                db.execute("PRAGMA secure_delete=OFF")
                for words in (["An old question " * 40] * 5, [""] * 5):
                    with db:
                        db.execute("DELETE FROM turns WHERE chat='old'")
                        db.executemany("INSERT INTO turns(client,chat,asked,question,answered) "
                                       "VALUES ('claude','old','',?,'')", [(text,) for text in words])
            self.assertEqual(self.on_disk("An old question"), ["conversations.sqlite"])
            with patch.object(hooks, "__file__", str(place / "conversation_hooks.py")), \
                    sender.workspace(self.root / sender.STATE):
                hooks.sweep(self.root)
            self.assertEqual(self.on_disk("An old question"), [])

    def test_an_app_can_leave_whatever_became_of_its_file(self):
        self.connect("chat")
        for client, happened in (("codex", "tracked"), ("codex", "read-only"),
                                 ("antigravity", "tracked"), ("antigravity", "read-only")):
            with self.subTest(client=client, happened=happened):
                self.assertEqual(self.act("apps", clients="claude," + client), "Done")
                path = self.root / hooks.CONFIG[client]
                if happened == "tracked":
                    self.git(self.root, "add", "-f", hooks.CONFIG[client])
                else:
                    path.chmod(0o444)
                self.assertEqual(self.act("apps", clients="claude"), "Done")
                self.assertEqual(self.shown("mode", "clients", "issue"), ("chat", "claude", ""))
                self.assertFalse(path.exists() and b"--receive-hook" in path.read_bytes())
                self.git(self.root, "update-index", "--force-remove", hooks.CONFIG[client])

    def test_the_helper_is_a_new_one_before_antigravity_records(self):
        """A repeat does not see any more that the helper is an old one, because the hook is there already."""
        self.connect("summary")
        self.act("apps", clients="claude")
        done, real = [], gui.cli

        def cut_off(root, *args):
            if args[:2] == ("--hooks", "enable"):
                raise KeyboardInterrupt
            return real(root, *args)
        with patch.object(gui, "update_helper", lambda root, step: done.append(step)), \
                patch.object(gui, "cli", cut_off), self.assertRaises(KeyboardInterrupt):
            self.act("apps", clients="claude,antigravity")
        self.assertEqual(done[-1], "--update")

    def test_a_clock_that_was_set_back_does_not_stop_the_sender(self):
        self.connect("chat")
        self.check()
        self.note("After the clock was set back")
        self.turn("claude", 1, "Also sent", "Its reply")
        with patch.object(relay.time, "time", lambda now=time.time(): now - 86400):
            self.check(due=False)
        self.assertEqual((self.site.notes, self.site.chats), (["After the clock was set back"], ["Also sent"]))

    def test_a_first_save_that_was_cut_off_can_be_repeated(self):
        """Its file is there and empty."""
        home = self.home / "another login"
        home.mkdir()
        with patch.dict(os.environ, HOME=str(home), USERPROFILE=str(home)):
            for opened in (gui.index, sender.registry):
                with self.subTest(opened.__name__), patch.object(sqlite3, "connect", side_effect=KeyboardInterrupt), \
                        self.assertRaises(KeyboardInterrupt), opened(create=True):
                    pass
            self.assertEqual(gui.list_folders(), [])

    def test_a_connect_that_was_cut_off_tells_the_choice_again(self):
        self.connect("chat")
        real = relay.connect_project

        def cut_off(*args, **options):
            real(*args, **options)
            raise KeyboardInterrupt
        with patch.object(relay, "connect_project", cut_off), self.assertRaises(KeyboardInterrupt):
            self.connect()
        self.assertIsNone(self.site.choice)
        self.check()
        self.assertEqual(self.site.choice, ("chat", 60))

    def test_the_stores_keep_the_form_of_version_23(self):
        self.connect("chat")
        self.turn("claude", 1, "A question", "Its reply")
        self.check()
        self.bar("off")
        with hooks.store(self.root) as db:
            self.assertEqual(db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall(),
                             [("controls",), ("turns",)])
            self.assertEqual([row[1] for row in db.execute("PRAGMA table_info(turns)")],
                             ["seq", "client", "chat", "epoch", "turn", "asked", "question", "answered", "reply"])
            self.assertEqual(db.execute("SELECT count(*) FROM turns").fetchone(), (1,))
        self.assertEqual(set(self.controls()) & {sender.CHOICE, sender.SEEN, sender.STAMPS},
                         {sender.CHOICE, sender.SEEN, sender.STAMPS})


# The fixture class brings its own tests along. They already run in their own file.
for name in [n for n in dir(base.DualCapture) if n.startswith("test_")]:
    if name not in vars(Bar):
        setattr(Bar, name, None)

if __name__ == "__main__":
    base.main()
