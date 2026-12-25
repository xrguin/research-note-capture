"""The daily sentence through the installed hooks, fictional data only, no network and no model."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import conversation_hooks as hooks
import daily_line
import folder_mode
import github_sender as sender
import gui_actions as gui
import project_timer
import relay_sender as relay
import test_dual_capture as dual

LINE = "Progress today: "
SENTENCE = "The fictional bridge held three of four loads."

# Ends the process after the N-th step of a save, like a kill.
KILL = """
import os, sys
sys.path.insert(0, sys.argv[1])
from pathlib import Path
import daily_line
NAMES = {"save", "save_note", "finish", "keep", "capture", "record_draft", "sync", "write", "collect",
         "reconcile", "prepare", "_git"}
left = [int(sys.argv[3])]
def step(frame, event, arg):
    code = frame.f_code
    if event == "return" and code.co_name in NAMES and code.co_filename.startswith(sys.argv[1]):
        left[0] -= 1
        if not left[0]:
            os._exit(9)
sys.setprofile(step)
daily_line.save(Path(sys.argv[2]))
"""


def local(*args):
    return datetime(*args, tzinfo=ZoneInfo("America/Indiana/Indianapolis")).astimezone(timezone.utc)


@unittest.skipUnless(dual.runs_here(), "Needs a standard Windows login")
class Hooked(unittest.TestCase):
    git, native, APPS = dual.DualCapture.git, dual.DualCapture.native, dual.DualCapture.APPS

    def setUp(self):
        dual.DualCapture.setUp(self)
        if "mode" in (gui.perform.__doc__ or "") or (HERE / "folder_mode.py").exists():
            gui.perform("mode", self.root, mode="summary")
            self.on_since_yesterday()

    def on_since_yesterday(self):
        with hooks.store(self.root) as db, db:
            db.execute("INSERT OR REPLACE INTO controls VALUES (?,?)", (
                daily_line.LEFT_OFF, daily_line.day_of(datetime.now(timezone.utc) - timedelta(days=1))))

    def raw(self, client, event, number, text, session=None, **fields):
        body = {"hook_event_name": event, "session_id": session or "fictional-session-" + client,
                "cwd": str(self.root), "permission_mode": "default",
                "prompt" if event == hooks.PROMPT else "last_assistant_message": text, **fields}
        if client == "codex":
            body["turn_id"] = f"fictional-turn-{number}"
        if client == "antigravity":
            body = self.native(event, text, session or dual.CHAT, **fields)
        done = subprocess.run(self.commands[client][event], cwd=self.root, input=json.dumps(body).encode(),
                              capture_output=True, timeout=20)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def ask(self, client="claude", number=1, text="A fictional question", **fields):
        out = self.raw(client, hooks.PROMPT, number, text, **fields)
        if out.strip() == (b"{}" if client == "antigravity" else b""):
            return False
        self.assertEqual(json.loads(out), {"injectSteps": [{"systemMessage": {"systemMessage": daily_line.ASK}}]}
                         if client == "antigravity" else {"hookSpecificOutput": {
                             "hookEventName": "UserPromptSubmit", "additionalContext": daily_line.ASK}})
        if client == "antigravity":  # it stays in the conversation
            steps = self.steps[fields.get("session") or dual.CHAT]
            steps.append(dual.step(len(steps), "SYSTEM_MESSAGE", daily_line.ASK, source="SYSTEM"))
        return True

    def answer(self, client="claude", number=1, text="A fictional reply", **fields):
        self.assertEqual(json.loads(self.raw(client, hooks.STOP, number, text, **fields)), {})

    def talk(self, number, reply="A fictional reply", client="claude", **fields):
        asked = self.ask(client, number, **fields)
        self.answer(client, number, reply)
        return asked

    def states(self):
        with hooks.store(self.root) as db:
            return [state for _, _, state in daily_line.states(db)]

    def line(self):
        return next((state["line"] for state in self.states() if state.get("line")), None)

    def shift(self, **delta):
        """Move everything recorded so far into the past."""
        def move(raw):
            return (datetime.fromisoformat(raw) - timedelta(**delta)).isoformat() if raw else raw
        with hooks.store(self.root) as db, db:
            for seq, asked, answered in db.execute("SELECT seq,asked,answered FROM turns").fetchall():
                db.execute("UPDATE turns SET asked=?,answered=? WHERE seq=?", (move(asked), move(answered), seq))
            for day, chat, state in daily_line.states(db):
                state.update({name: move(state[name]) for name in ("at", "open") if state.get(name)})
                daily_line.keep(db, day, chat, state)

    def notes(self):
        with sender.workspace(self.root / sender.STATE) as (pub, host):
            return [row for row in host.current() if row["question"] == "Daily progress"]

    def pending(self):
        with sender.workspace(self.root / sender.STATE) as (pub, _):
            return pub.pending()

    def sentence(self, text=SENTENCE, client="claude"):
        """Three messages, the third reply holds the sentence."""
        self.assertFalse(self.talk(1, client=client))
        self.assertFalse(self.talk(2, client=client))
        self.assertTrue(self.ask(client, 3))
        self.answer(client, 3, "Done.\n\n" + LINE + text)


class Sentence(Hooked):
    def test_asked_read_saved_and_revised_in_every_app(self):
        for client in hooks.CONFIG:
            self.sentence(f"The fictional {client} test is complete.", client)
        self.assertEqual(daily_line.save(self.root), 3)
        self.assertEqual(daily_line.save(self.root), 0)
        first = {daily_line.read_note(n)["app"]: n for n in self.notes()}
        self.assertEqual(sorted(first), ["antigravity", "claude", "codex"])
        self.assertEqual(first["antigravity"]["finding"], "The fictional antigravity test is complete.")
        note = first["claude"]
        self.assertEqual(note["finding"], "The fictional claude test is complete.")
        found = daily_line.read_note(note)
        self.assertTrue(note["title"].endswith("claude " + found["chat"]))
        self.assertLess(abs(found["at"] - datetime.now(timezone.utc).timestamp()), 60)
        # No new request before two hours have passed and a reply has come since.
        self.assertFalse(self.talk(4))
        self.shift(hours=1, minutes=50)
        self.assertFalse(self.talk(5))
        self.shift(minutes=20)
        today = daily_line.day_of(datetime.now(timezone.utc))
        if today != daily_line.day_of(datetime.now(timezone.utc) - timedelta(hours=3)):
            self.skipTest("Within three hours of midnight")
        self.assertTrue(self.ask(number=6))
        self.answer(number=6, text="**Progress today:** All four fictional loads held.")
        self.assertEqual(daily_line.save(self.root), 1)
        claude = [n for n in self.notes() if daily_line.read_note(n)["app"] == "claude"]
        self.assertEqual([(n["id"], n["revision"], n["finding"]) for n in claude],
                         [(note["id"], 2, "All four fictional loads held.")])

    def test_two_hours_without_a_reply_asks_nothing(self):
        self.sentence()
        self.shift(hours=3)
        with hooks.store(self.root) as db, db:
            db.execute("UPDATE turns SET answered=?", ((datetime.now(timezone.utc) - timedelta(hours=4)).isoformat(),))
        self.assertFalse(self.ask(number=4))

    def test_forgotten_four_times_at_most(self):
        self.assertEqual([self.talk(n) for n in range(1, 9)], [False, False, True, True, True, True, False, False])
        self.assertIsNone(self.line())

    def test_interrupted_reply_is_asked_again_and_line_is_only_read_on_request(self):
        self.talk(1, LINE + "Not asked for.")
        self.talk(2)
        self.assertIsNone(self.line())
        self.assertTrue(self.ask(number=3))  # no reply hook follows
        self.assertTrue(self.ask(number=4, text="Another fictional question", permission_mode="plan"))
        self.answer(number=4, text=LINE + SENTENCE)
        self.answer(number=4, text=LINE + "A second run of the hook.")
        self.assertEqual(self.line(), SENTENCE)

    def test_later_reply_after_another_tool_is_read(self):
        self.talk(1)
        self.talk(2)
        self.assertTrue(self.ask(number=3))
        self.answer(number=3)
        self.answer(number=3, text=LINE + SENTENCE, stop_hook_active=True)
        self.assertEqual(self.line(), SENTENCE)
        with hooks.store(self.root) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM turns").fetchone()[0], 3)

    def test_same_message_twice_asks_once(self):
        self.talk(1, client="codex")
        self.talk(2, client="codex")
        self.assertTrue(self.ask("codex", 3))
        # The same event again, for example from a second settings file.
        self.assertFalse(self.ask("codex", 3))
        self.assertEqual(self.states()[0]["tries"], 1)

    def test_private_switches_the_chat_off_for_the_day(self):
        for mark in ("[private] A fictional question", "Off the record: a fictional question"):
            session = "fictional-" + str(len(mark))
            for n in (1, 2):
                self.ask(number=n, session=session)
                self.answer(number=n, session=session)
            self.assertTrue(self.ask(number=3, session=session))
            self.assertFalse(self.ask(number=4, text=mark, session=session))  # sent while the reply runs
            self.answer(number=4, text=LINE + "Fictional private work.", session=session)
            for n in (5, 6, 7):
                self.assertFalse(self.ask(number=n, session=session))
                self.answer(number=n, text=LINE + "Later fictional work.", session=session)
        self.assertIsNone(self.line())
        # Another chat is asked, and on the next day this one is asked again.
        self.assertEqual([self.talk(n, client="codex") for n in (1, 2, 3)], [False, False, True])
        self.shift(days=1)
        with hooks.store(self.root) as db, db:
            for day, chat, state in daily_line.states(db):
                db.execute("DELETE FROM controls WHERE key=?", (f"daily/{day}/{chat}",))
                daily_line.keep(db, daily_line.day_of(datetime.now(timezone.utc) - timedelta(days=1)), chat, state)
        session = "fictional-" + str(len("[private] A fictional question"))
        asked = []
        for n in (8, 9, 10):
            asked.append(self.ask(number=n, session=session))
            self.answer(number=n, session=session)
        self.assertEqual(asked, [False, False, True])

    def test_antigravity_tells_only_with_the_reply_what_a_message_was(self):
        def third(session, text, reply, **fields):
            """The request comes with a message that waited, so the event names the one before."""
            for n in (1, 2):
                self.assertFalse(self.ask("antigravity", n, session=session))
                self.answer("antigravity", n, session=session)
            self.assertTrue(self.ask("antigravity", 3, None, session=session, lastUserInput="A fictional question"))
            text and self.steps[session].append(dual.asked(len(self.steps[session]), text, created_at=datetime.now(timezone.utc).isoformat()))
            self.answer("antigravity", 3, LINE + reply, session=session, **fields)
            return self.ask("antigravity", 4, session=session)
        # Private, or nobody can tell: the request is taken back, no line is read and none is asked for today.
        self.assertFalse(third("fictional-private", "[private] A fictional question", "Fictional private work."))
        self.assertFalse(third("fictional-unreadable", "A fictional question", "Unknown work.", transcriptPath=""))
        self.assertEqual([state.get("open") for state in self.states()], [None, None])
        self.assertEqual([state["private"] for state in self.states()], [1, 1])
        self.assertIsNone(self.line())
        # Typed while the folder was off. Even without the rule for that day its words count for nothing.
        def change():
            for mode in ("off", "summary"):
                gui.perform("mode", self.root, mode=mode)
            self.on_since_yesterday()
        session = "fictional-off"
        for n in (1, 2):
            self.ask("antigravity", n, session=session)
            self.answer("antigravity", n, session=session)
        self.steps[session].append(dual.asked(len(self.steps[session]), "A fictional question", created_at=datetime.now(timezone.utc).isoformat()))
        change()
        self.assertTrue(self.ask("antigravity", 3, None, session=session, lastUserInput="A fictional question"))
        self.answer("antigravity", 3, LINE + "Work from while the folder was off.", session=session)
        self.assertIsNone(self.line())
        self.assertTrue(self.ask("antigravity", 4, session=session))
        self.answer("antigravity", 4, LINE + SENTENCE, session=session)
        self.assertEqual(self.line(), SENTENCE)

    def test_subagents_and_machine_notices_are_neither_counted_nor_asked(self):
        for n in range(1, 5):
            self.assertFalse(self.ask(number=n, agent_id="a", agent_type="worker"))
        self.talk(5)
        self.talk(6)
        self.assertFalse(self.ask(number=7, text="<task-notification> A fictional task"))
        self.assertTrue(self.ask(number=8))

    def test_lines_that_must_not_leave_are_dropped_and_others_tidied(self):
        for bad in ("password: made-up-credential", "Saved grid_error.png for review.",
                    "Results are in results/grid/error today.", "Changed src/solver.py to converge.",
                    "See /Users/someone/fiction.", "See www.example.invalid now.", "Mail a@example.invalid about it."):
            self.assertFalse(daily_line.usable(daily_line.tidy(bad)), bad)
        self.assertEqual(daily_line.tidy("Ran `the solver`: error < 5 % -> **done**."),
                         "Ran the solver: error below 5 % to done.")
        for bad in ("Moved fig/v2/error_map.", "Saved in results/grid_error.", "Redrew error.fig today."):
            self.assertFalse(daily_line.usable(bad), bad)
        for good in ("Input/output and 3/4 of the loads passed.", "The error is 2.0 +/- 0.1 percent.", "Set to 16 W/m/K.",
                     "Did 12 runs/day until 12/23/2026.", "Compared RANS/LES/DNS and H2O/NaCl/KCl.", "Updated figures/tables."):
            self.assertTrue(daily_line.usable(good), good)
        long = daily_line.tidy("word " * 100)
        self.assertLessEqual(len(long), 320)
        self.assertTrue(daily_line.usable(long))
        self.sentence("token: abcdefgh12345678")
        self.assertIsNone(self.line())
        for n, empty in enumerate(("None.", "...", "<one plain English sentence>",
                                   "<one plain English sentence of at most 300 characters>")):
            self.answer(number=3, text=LINE + empty)
            self.assertIsNone(self.line(), empty)
        self.assertTrue(self.ask(number=4))

    def test_a_sentence_given_after_midnight_is_saved_on_the_day_of_the_request(self):
        self.sentence()
        yesterday = daily_line.day_of(datetime.now(timezone.utc) - timedelta(days=1))
        with hooks.store(self.root) as db, db:
            (day, chat, state), = daily_line.states(db)
            db.execute("DELETE FROM controls WHERE key=?", (f"daily/{day}/{chat}",))
            daily_line.keep(db, yesterday, chat, state)
        self.assertEqual(daily_line.save(self.root), 1)
        self.assertEqual([note["day"] for note in self.notes()], [yesterday])

    def test_a_very_long_line_is_cut(self):
        self.sentence("The fictional error fell. " * 500)
        self.assertTrue(300 < len(self.line()) <= 320)
        self.assertEqual(daily_line.save(self.root), 1)

    def test_a_private_message_that_version_23_recorded_counts(self):
        self.ask(number=1, text="[private] A fictional question")
        self.answer(number=1)
        with hooks.store(self.root) as db, db:
            db.execute("DELETE FROM controls WHERE key GLOB 'daily/*'")      # version 23 kept no such row
        self.assertEqual([self.talk(n) for n in (2, 3, 4, 5)], [False] * 4)

    def test_a_folder_from_version_23_is_asked_from_the_next_day_on(self):
        # Sent into a running reply, the row of a private message looks like the text of a program.
        self.ask(number=1)
        self.ask(number=2, text="[private] A fictional question")
        self.answer(number=2)
        with hooks.store(self.root) as db, db:
            db.execute("DELETE FROM controls WHERE key GLOB 'daily*'")       # version 23 kept nothing of this kind
        self.assertEqual([self.talk(n) for n in (3, 4, 5, 6)], [False] * 4)
        self.shift(days=1)
        self.on_since_yesterday()
        self.assertEqual([self.talk(n) for n in (7, 8, 9)], [False, False, True])

    def test_an_app_that_is_added_is_asked_from_the_next_day_on(self):
        self.talk(1, client="codex")
        self.talk(2, client="codex")
        self.assertTrue(self.ask("codex", 3))
        gui.perform("apps", self.root, clients="claude,antigravity")
        # Nobody records what is typed into Codex now, so nobody knows whether it is private.
        gui.perform("apps", self.root, clients="claude,codex,antigravity")
        self.assertEqual([self.talk(n, LINE + "Unknown work.", client="codex") for n in (4, 5, 6)], [False] * 3)
        self.assertIsNone(self.line())
        self.on_since_yesterday()
        self.assertTrue(self.ask("codex", 7))

    def test_a_private_message_counts_also_beside_a_damaged_row(self):
        self.ask(number=1)
        old = daily_line.day_of(datetime.now(timezone.utc) - timedelta(days=15))
        with hooks.store(self.root) as db, db:
            chat, = db.execute("SELECT chat FROM turns").fetchone()
            db.execute("INSERT INTO controls VALUES (?,'{half')", (f"daily/{old}/{chat}",))
        self.ask(number=2, text="[private] A fictional question")
        self.answer(number=2)
        daily_line.save(self.root)      # the damaged row is too old and goes
        self.assertEqual([self.talk(n) for n in (3, 4, 5, 6)], [False] * 4)

    def test_a_damaged_row_stops_neither_the_other_chats_nor_the_cleaning(self):
        self.sentence()
        today = daily_line.day_of(datetime.now(timezone.utc))
        with hooks.store(self.root) as db, db:
            for n, (day, value) in enumerate(((today, "{half"), (today, "[1,2]"), ("2026-01-01", "{half"))):
                db.execute("INSERT INTO controls VALUES (?,?)", (f"daily/{day}/claude-{n:032x}", value))
            db.execute("INSERT INTO controls VALUES (?,CAST(X'FF7B' AS TEXT))", (f"daily/{today}/claude-{9:032x}",))
        self.assertEqual(daily_line.save(self.root), 1)
        folder_mode.choose(self.root, "off")
        self.assertEqual(folder_mode.choose(self.root, "summary"), "Notes stay on this computer")
        with hooks.store(self.root) as db:
            left = db.execute("SELECT count(*) FROM controls WHERE key GLOB 'daily/2026-01-01/*'").fetchone()
        self.assertEqual(left, (0,))

    def test_off_asks_reads_and_saves_nothing(self):
        self.sentence()
        gui.perform("pause", self.root)
        self.assertEqual([self.talk(n, LINE + "While off.") for n in (4, 5, 6)], [False] * 3)
        self.assertEqual(daily_line.save(self.root), 0)
        self.assertEqual(self.line(), SENTENCE)

    def test_no_sentence_on_a_day_on_which_the_folder_was_off(self):
        self.talk(1)
        self.talk(2)
        self.assertTrue(self.ask(number=3))
        folder_mode.choose(self.root, "off")
        self.talk(4)
        self.assertEqual(folder_mode.choose(self.root, "summary"), "Notes stay on this computer")
        # The request from before could still bring what was said meanwhile.
        self.assertEqual([self.talk(n, LINE + "Done while off.") for n in (5, 6, 7, 8)], [False] * 4)
        self.assertIsNone(self.line())
        folder_mode.choose(self.root, "summary")  # nothing changes, so the mark stays the one of today
        self.shift(days=1)
        with hooks.store(self.root) as db, db:
            db.execute("UPDATE controls SET value=? WHERE key=?",
                       (daily_line.day_of(datetime.now(timezone.utc) - timedelta(days=1)), daily_line.LEFT_OFF))
        self.assertEqual([self.talk(n, LINE + SENTENCE) for n in (9, 10, 11)], [False, False, True])
        self.assertEqual(self.line(), SENTENCE)
        folder_mode.choose(self.root, "summary")  # it was not Off, so today stays as it is
        with hooks.store(self.root) as db:
            self.assertNotIn((daily_line.day_of(datetime.now(timezone.utc)),),
                             db.execute("SELECT value FROM controls WHERE key=?", (daily_line.LEFT_OFF,)).fetchall())

    def test_a_fault_leaves_the_hook_as_it_was(self):
        self.talk(1)
        self.talk(2)
        with hooks.store(self.root) as db, db:
            chat, = db.execute("SELECT chat FROM turns").fetchone()
            db.execute("INSERT INTO controls VALUES (?,'not json')",
                       (f"daily/{daily_line.day_of(datetime.now(timezone.utc))}/{chat}",))
        self.assertEqual(self.raw("claude", hooks.PROMPT, 3, "A fictional question"), b"")
        self.answer(number=3, text=LINE + SENTENCE)
        self.answer(number=3, text=LINE + SENTENCE, stop_hook_active=True)
        with hooks.store(self.root) as db:
            self.assertEqual(db.execute("SELECT count(*),count(answered) FROM turns").fetchone(), (3, 3))

    def test_old_state_is_deleted_after_14_days(self):
        with hooks.store(self.root) as db, db:
            today = datetime.now(timezone.utc)
            for age in (13, 15):
                daily_line.keep(db, daily_line.day_of(today - timedelta(days=age)), "claude-" + "0" * 16, {})
        daily_line.save(self.root)
        self.assertEqual(len(self.states()), 1)

    def test_the_check_saves_before_it_sends(self):
        self.sentence()
        seen = []
        def send(**kwargs):
            seen.append(len(self.notes()))
            return {"Fictional": {}}
        with patch.object(relay, "send_once", send):
            project_timer.tick(("u", "a", "Fictional", "w"))
        self.assertEqual(seen, [1])

    def one_note(self, text):
        self.assertEqual([(n["finding"], n["id"]) for n in self.notes()],
                         [(text, self.notes()[0]["id"])])
        self.assertEqual(self.pending(), 0)
        self.assertFalse(any(state.get("unsent") for state in self.states()))

    def killed_at_every_step(self, newer=None):
        """Kill the save at each step, then let the next check run."""
        folder = self.root / ".project-monitor"
        before = {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}
        step = 0
        while True:
            step += 1
            # Write in place, because the folder is bound to the identity of its files.
            for path in [p for p in folder.rglob("*") if p.is_file()]:
                if path not in before:
                    path.chmod(0o600)       # Git writes read-only files
                    path.unlink()
            for path, data in before.items():
                if not path.exists() or path.read_bytes() != data:
                    if path.exists():
                        path.chmod(0o600)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
            done = subprocess.run([sys.executable, "-I", "-B", "-c", KILL, str(HERE), str(self.root), str(step)],
                                  capture_output=True, timeout=30)
            if done.returncode == 0:
                return step - 1
            self.assertEqual(done.returncode, 9, done.stderr)
            if newer:
                with hooks.store(self.root) as db, db:
                    for day, chat, state in daily_line.states(db):
                        daily_line.keep(db, day, chat, dict(state, line=newer, unsent=1,
                                                           at=datetime.now(timezone.utc).isoformat()))
            try:
                daily_line.save(self.root)
                self.one_note(newer or self.next_line)
            except AssertionError as error:
                raise AssertionError(f"Killed at step {step}: {error}") from None

    def test_the_research_page_saves_it_too(self):
        """Without a connected folder there is no five-minute check."""
        import dashboard
        self.sentence()
        self.assertEqual(self.notes(), [])
        page = dashboard.Session(gui).research_data({"action": "research", "day": ""})
        self.assertEqual([entry["text"] for project in page["projects"] for entry in project["entries"]], [SENTENCE])
        self.assertEqual(page["projects"][0]["entries"][0]["app"], "claude")

    def test_killed_first_save_stays_one_note(self):
        self.sentence()
        self.next_line = SENTENCE
        self.assertGreater(self.killed_at_every_step(), 20)

    def test_killed_revision_stays_one_note(self):
        self.sentence()
        daily_line.save(self.root)
        with hooks.store(self.root) as db, db:
            (day, chat, state), = daily_line.states(db)
            daily_line.keep(db, day, chat, dict(state, line="A newer fictional sentence.", unsent=1,
                                                at=datetime.now(timezone.utc).isoformat()))
        self.next_line = "A newer fictional sentence."
        self.assertGreater(self.killed_at_every_step(), 20)

    def test_killed_save_and_then_a_newer_sentence(self):
        self.sentence()
        self.assertGreater(self.killed_at_every_step(newer="A sentence from after the kill."), 20)


class Days(unittest.TestCase):
    """Times that a test cannot wait for, with direct calls."""

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE controls(key TEXT PRIMARY KEY, value TEXT)")
        self.db.execute("CREATE TABLE turns(seq INTEGER PRIMARY KEY, chat TEXT, question TEXT, asked TEXT, answered TEXT)")
        self.db.execute("INSERT INTO controls VALUES (?,'2026-01-01')", (daily_line.LEFT_OFF,))
        self.chat = "claude-" + "1" * 16
        self.pub = type("Pub", (), {"control": lambda _, key: None})()

    def message(self, now, text="A fictional question"):
        self.db.execute("INSERT INTO turns(chat,question,asked) VALUES (?,?,?)",
                        (self.chat, None if "[private]" in text else "", now.isoformat()))
        return daily_line.hook(self.db, self.pub, "claude", self.chat,
                               {"hook_event_name": "UserPromptSubmit", "prompt": text}, now)

    def reply(self, now, text="Done."):
        self.db.execute("UPDATE turns SET answered=? WHERE answered IS NULL", (now.isoformat(),))
        daily_line.hook(self.db, self.pub, "claude", self.chat,
                        {"hook_event_name": "Stop", "last_assistant_message": text}, now)

    def days(self):
        return [(day, state.get("line"), "open" in state) for day, _, state in daily_line.states(self.db)]

    def test_reply_after_midnight_belongs_to_the_day_of_the_request(self):
        for minute in (10, 20):
            self.message(local(2026, 12, 23, 23, minute))
            self.reply(local(2026, 12, 23, 23, minute + 1))
        self.assertTrue(self.message(local(2026, 12, 23, 23, 50)))
        self.reply(local(2026, 12, 24, 0, 10), LINE + "The evening run is complete.")
        self.assertEqual(self.days(), [("2026-12-23", "The evening run is complete.", False)])
        self.assertIsNone(self.message(local(2026, 12, 24, 0, 11)))

    def test_the_count_starts_again_at_midnight_in_indianapolis(self):
        # 04:30 and 05:30 UTC are before and after midnight in Indianapolis.
        early = local(2026, 12, 23, 23, 30)
        self.message(early)
        self.message(early + timedelta(minutes=1))
        late = local(2026, 12, 24, 0, 30)
        self.assertIsNone(self.message(late))
        self.assertIsNone(self.message(late + timedelta(minutes=1)))
        self.assertTrue(self.message(late + timedelta(minutes=2)))

    def test_a_private_answer_after_midnight_makes_that_day_private(self):
        for first in ((), ("A fictional question",)):       # alone, or sent into a running reply
            self.setUp()
            for minute, text in enumerate((*first, "[private] A fictional question"), 50):
                self.message(local(2026, 12, 23, 23, minute), text)
            self.db.execute("UPDATE turns SET answered='' WHERE seq>1")     # as the hook leaves a joined message
            self.reply(local(2026, 12, 24, 0, 30))
            for minute in range(4):
                self.assertIsNone(self.message(local(2026, 12, 24, 1, minute)))
                self.reply(local(2026, 12, 24, 1, minute, 30))
            asked = [bool(self.message(local(2026, 12, 25, 9, minute))) for minute in range(3)]
            self.assertEqual(asked, [False, False, True])

    def test_an_answered_request_of_yesterday_ends(self):
        for minute in (1, 2, 3):
            self.message(local(2026, 12, 23, 22, minute))
            self.reply(local(2026, 12, 23, 22, minute, 30))
        self.message(local(2026, 12, 24, 9, 0))
        self.reply(local(2026, 12, 24, 9, 1), LINE + "A habit, not a request of today.")
        self.assertEqual(self.days(), [("2026-12-23", None, False)])

    def test_shared_nothing_is_off(self):
        stopped = type("Pub", (), {"control": lambda _, key: '["a","b",1,"stopped"]' if key != "paused" else "no"})()
        self.assertTrue(daily_line.off(stopped))
        self.assertFalse(daily_line.off(self.pub))
        shared, self.pub = self.pub, stopped  # still records, shares nothing: nothing is asked or read
        now = local(2026, 12, 23, 12, 0)
        self.assertEqual([self.message(now + timedelta(minutes=n)) for n in range(3)], [None] * 3)
        self.assertEqual(self.days(), [])
        # A private message counts also then. Later the folder is on Summary again.
        self.message(now + timedelta(minutes=4), "[private] A fictional question")
        self.pub = shared
        self.assertEqual([self.message(now + timedelta(minutes=n)) for n in range(5, 9)], [None] * 4)


if __name__ == "__main__":
    dual.main()
