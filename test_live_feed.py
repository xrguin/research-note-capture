"""The data of the Live Monitor from real stores in a temporary home, with fictional chats. No network."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import codex_note
import conversation_hooks as hooks
import figures
import github_sender as sender
import gui_actions as gui
import live_feed

SESSION = "fictional-session-0001"


class Base(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="pm-live-")
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        env = patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home))
        env.start()
        self.addCleanup(env.stop)
        self.choice = {}
        self.feed = live_feed.Feed(peek=self.peek)
        self.roots = []

    def peek(self, root):
        return self.choice.get(root.name, {"mode": "summary", "pending": "", "minutes": 60, "site": ""})

    def project(self, name="pendulum-demo", register=True):
        root = self.home / name
        root.mkdir()
        command, env = gui.desktop.git_command()
        subprocess.run([*command, "init", "-q", "--template=", "."], cwd=root, env=env, check=True)
        gui.add(root, name, "claude")
        gui.perform("mode", root, mode="summary")       # a new folder is Off and takes no note
        if register:
            with sender.registry(create=True) as db:
                sender.register(db, name, root, True)
        self.roots.append(root)
        return root

    def turn(self, root, asked, answered=None, chat=SESSION, client="claude", text="x"):
        """One row as a hook writes it. Times are seconds ago."""
        def stamp(ago):
            return (datetime.now(timezone.utc) - timedelta(seconds=ago)).isoformat()
        label = codex_note.session_label(root / sender.STATE, client, chat)
        with hooks.store(root) as db, db:
            db.execute("INSERT INTO turns(client,chat,asked,question,answered,reply) VALUES (?,?,?,?,?,?)",
                       (client, label, stamp(asked), text, None if answered is None else stamp(answered),
                        None if answered is None else text))

    def live(self):
        """One reading with everything, the slow sources included."""
        for _ in range(3):
            data = self.feed.live(lambda path: "key:" + Path(path).name)
            self.feed.collector.join()
            if self.feed.refresher:
                self.feed.refresher.join()
        return self.feed.live(lambda path: "key:" + Path(path).name)

    def lab(self, root, *, session=SESSION, doing="changed control.py", busy=1, ago=5, goal="", progress=""):
        folder = self.home / ".research-lab/v5"
        folder.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(folder / "live.sqlite3")
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS live_sessions (session_id,path_key,client,doing,busy,updated_at)")
            db.execute("CREATE TABLE IF NOT EXISTS live_activity (path_key,goal,goal_progress,updated_at)")
            db.execute("DELETE FROM live_sessions")
            db.execute("DELETE FROM live_activity")
            key = os.path.normcase(str(root))
            db.execute("INSERT INTO live_sessions VALUES (?,?,?,?,?,?)",
                       (session, key, "claude", doing, busy, time.time() - ago))
            db.execute("INSERT INTO live_activity VALUES (?,?,?,?)", (key, goal, progress, time.time()))
        db.close()

    def schedule(self, root, ago):
        with sender.registry() as db:
            workspace, = db.execute("SELECT origin FROM projects WHERE root=?", (str(root),)).fetchone()
            db.execute("CREATE TABLE IF NOT EXISTS relay_schedule (workspace TEXT PRIMARY KEY, "
                       "version INTEGER NOT NULL, last_pass INTEGER NOT NULL)")
            db.execute("INSERT OR REPLACE INTO relay_schedule VALUES (?,1,?)", (workspace, int(time.time() - ago)))


class LiveData(Base):
    def setUp(self):
        super().setUp()
        now = datetime.now(figures.ZONE)
        if now.hour < 4:
            # The fictional times need a day that has lasted four hours. Further east it is noon of the same day.
            noon = patch.object(figures, "ZONE", timezone(now.utcoffset() + timedelta(hours=12 - now.hour)))
            noon.start()
            self.addCleanup(noon.stop)

    def test_folders_chats_and_spans(self):
        root = self.project()
        self.project("old-tests")
        self.choice["old-tests"] = {"mode": "off", "pending": "", "minutes": 60, "site": ""}
        self.turn(root, 3000, 2900)
        self.turn(root, 2810, 2700)             # 90 seconds after the reply: one span
        self.turn(root, 2000, 1900)
        self.turn(root, 7200, chat="fictional-session-0002", client="codex")    # no reply for two hours
        self.turn(root, 600, chat="fictional-session-0003")                     # open: works
        self.turn(root, 90000, 89000, chat="fictional-session-0004")            # yesterday
        data = self.live()
        self.assertEqual((data["off"], data["day"]), (["old-tests"], figures.day_of(time.time())))
        folder, = data["folders"]
        self.assertEqual((folder["name"], folder["key"], folder["mode"]), ("pendulum-demo", "key:pendulum-demo",
                                                                          "summary"))
        working, first, silent = folder["chats"]
        self.assertEqual((working["busy"], working["doing"], len(working["spans"])), (True, "working", 1))
        self.assertAlmostEqual(working["spans"][0][1], time.time(), delta=5)
        self.assertEqual((first["busy"], first["doing"], len(first["spans"])), (False, "finished its turn", 2))
        self.assertAlmostEqual(first["spans"][0][1] - first["spans"][0][0], 300, delta=1)
        self.assertEqual((silent["app"], silent["busy"], silent["doing"]), ("codex", False, "idle"))
        self.assertEqual(silent["spans"][0][0], silent["spans"][0][1])
        self.assertEqual((folder["sent"], folder["next"], folder["goal"], folder["latest"], folder["figure"]),
                         (None, None, None, None, None))

    def test_research_lab_says_what_a_chat_does_and_the_goal(self):
        root = self.project()
        self.turn(root, 7200)
        self.lab(root, goal="Compare three grid sizes", progress="2/5 passed")
        folder, = self.live()["folders"]
        chat, = folder["chats"]
        self.assertEqual((chat["busy"], chat["doing"]), (True, "changed control.py"))
        self.assertEqual(folder["goal"], {"text": "Compare three grid sizes", "done": 2, "of": 5})
        self.lab(root, busy=0, ago=3600)
        chat, = self.live()["folders"][0]["chats"]
        self.assertFalse(chat["busy"])
        self.assertAlmostEqual(chat["spans"][0][1], time.time() - 3600, delta=5)
        self.lab(root, ago=1000)            # stopped from outside: busy only for a while
        self.assertFalse(self.live()["folders"][0]["chats"][0]["busy"])

    def test_goal_steps_note_and_figure_from_the_folder(self):
        root = self.project()
        (root / "research").mkdir()
        (root / "research/goal.json").write_text(json.dumps({"goal": "Find a stable step"}))
        health = root / ".research/health/claude.Mac"
        health.mkdir(parents=True)
        at = datetime.now(timezone.utc).isoformat()
        (health / "main.json").write_text(json.dumps({"task": "t", "steps": ["a", "b", "c"], "step": 2, "at": at}))
        (health / "old.json").write_text(json.dumps({"task": "t", "steps": ["a"], "step": "done",
                                                     "at": "2001-01-01T00:00:00+00:00"}))
        (root / "plot.png").write_text("x")
        for finding in ("", "Fixed the axis units."):
            body = dict(title="Axis check" + finding[:3], question="Is it right?", idea="Look", next="Plot")
            if finding:
                body.update(method="Run", evidence="Plot", limits="One case", finding=finding)
            subprocess.run([sys.executable, "-I", "-B", str(root / ".project-monitor/codex_note.py"),
                            "result" if finding else "question", "--chat", "fictional"], cwd=root,
                           input=json.dumps(body).encode(), capture_output=True, check=True)
            self.feed.slow.clear()
            folder, = self.live()["folders"]
            self.assertEqual(folder["latest"]["text"], finding or "Axis check")
        self.assertAlmostEqual(folder["latest"]["at"], time.time(), delta=60)
        self.assertEqual(folder["latest"]["computer"], live_feed.this_computer())
        self.assertEqual(folder["goal"], {"text": "Find a stable step", "done": 1, "of": 3})
        self.assertEqual(folder["figure"]["name"], "plot.png")
        (root / "research/goal.json").write_text(json.dumps({"goal": "Done", "status": "done"}))
        self.feed.slow.clear()
        self.assertIsNone(self.live()["folders"][0]["goal"])

    def record(self, root, *events, client="claude"):
        """Events as the real hook records them: a message, or None for the reply. Seconds ago are given with each."""
        label = codex_note.session_label(root / sender.STATE, client, SESSION)
        with hooks.store(root) as db, db:
            for _, prompt in events:
                event = ({"hook_event_name": hooks.STOP, "last_assistant_message": "Done."} if prompt is None
                         else {"hook_event_name": hooks.PROMPT, "prompt": prompt})
                hooks.record(db, client, label, event, "no", "registration")
            now = datetime.now(timezone.utc)
            rows = db.execute("SELECT seq FROM turns ORDER BY seq").fetchall()
            for (seq,), ago in zip(rows, [ago for ago, prompt in events if prompt is not None]):
                db.execute("UPDATE turns SET asked=? WHERE seq=?",
                           ((now - timedelta(seconds=ago)).isoformat(), seq))

    def bar(self):
        chat, = self.live()["folders"][0]["chats"]
        span, = chat["spans"]
        self.assertAlmostEqual(span[0], time.time() - 600, delta=10)
        return chat, span

    def test_a_notice_of_a_machine_leaves_the_running_bar(self):
        root = self.project()
        self.record(root, (600, "Run the sweep"), (300, "<task-notification>done</task-notification>"))
        chat, span = self.bar()
        self.assertEqual((chat["busy"], chat["doing"]), (True, "working"))
        self.assertAlmostEqual(span[1], time.time(), delta=10)

    def test_a_second_message_keeps_the_running_bar_from_the_first(self):
        root = self.project()
        self.record(root, (600, "Run the sweep"), (300, "And plot it"))
        chat, span = self.bar()
        self.assertTrue(chat["busy"])
        self.assertAlmostEqual(span[1], time.time(), delta=10)

    def test_one_reply_to_several_messages_finishes_the_turn(self):
        root = self.project()
        self.record(root, (600, "Run the sweep"), (300, "And plot it"), (0, None))
        chat, span = self.bar()
        self.assertEqual((chat["busy"], chat["doing"]), (False, "finished its turn"))
        self.assertAlmostEqual(span[1], time.time(), delta=10)

    def test_a_request_of_codex_itself_is_no_chat(self):
        root = self.project()
        ask = hooks.CODEX_SUGGESTION + " Suggest one."
        self.record_codex(root, "fictional-session-0002", (900, ask))
        self.record_codex(root, "fictional-session-0003", (600, "Run the sweep"), (400, ask), (300, None))
        chat, = self.live()["folders"][0]["chats"]
        self.assertEqual((chat["app"], len(chat["spans"])), ("codex", 1))
        self.assertAlmostEqual(chat["spans"][0][0], time.time() - 600, delta=10)
        self.record_codex(root, "fictional-session-0004", (200, ask))
        self.assertEqual(len(self.live()["folders"][0]["chats"]), 1)

    def test_a_chat_that_a_program_wakes_is_at_work_again(self):
        # Claude Code reports a finished background task to the chat. That is no message, and still work of the chat.
        root = self.project()
        notice = "<task-notification>done</task-notification>"
        self.record(root, (7200, "Run the sweep"), (0, None), (1200, notice))
        with hooks.store(root) as db, db:
            db.execute("UPDATE turns SET answered=? WHERE answered>''",
                       ((datetime.now(timezone.utc) - timedelta(seconds=7000)).isoformat(),))
        chat, = self.live()["folders"][0]["chats"]
        self.assertAlmostEqual(chat["at"], time.time() - 1200, delta=10)
        self.assertEqual([round((time.time() - end) / 100) for _, end in chat["spans"]], [70, 12])
        self.assertEqual((chat["busy"], chat["doing"]), (False, "finished its turn"))

    def test_a_private_message_from_before_a_pause_still_counts(self):
        root = self.project()
        label = codex_note.session_label(root / sender.STATE, "claude", SESSION)
        with hooks.store(root) as db, db:
            hooks.record(db, "claude", label, {"hook_event_name": hooks.PROMPT, "prompt": "[private] Run the sweep"},
                         "no", "registration")
            db.execute("UPDATE turns SET epoch='before the pause'")
            hooks.record(db, "claude", label, {"hook_event_name": hooks.STOP, "last_assistant_message": "Done."},
                         "no", "registration")
            question, asked, answered, reply = db.execute("SELECT question,asked,answered,reply FROM turns").fetchone()
        self.assertEqual((question, answered, reply), (None, asked, None))
        self.assertEqual(len(self.live()["folders"][0]["chats"]), 1)

    def test_a_private_message_of_a_person_still_counts(self):
        root = self.project()
        self.record(root, (600, "[private] Run the sweep"))
        self.assertEqual(len(self.live()["folders"][0]["chats"]), 1)
        self.record(root, (0, None))
        chat, = self.live()["folders"][0]["chats"]
        self.assertFalse(chat["busy"])

    def record_codex(self, root, session, *events):
        label = codex_note.session_label(root / sender.STATE, "codex", session)
        with hooks.store(root) as db, db:
            for number, (ago, prompt) in enumerate(events):
                event = ({"hook_event_name": hooks.STOP, "last_assistant_message": "Done."} if prompt is None
                         else {"hook_event_name": hooks.PROMPT, "prompt": prompt})
                hooks.record(db, "codex", label, dict(event, turn_id=f"turn-{number}"), "no", "registration")
                if prompt is not None:
                    db.execute("UPDATE turns SET asked=? WHERE seq=(SELECT max(seq) FROM turns)",
                               ((datetime.now(timezone.utc) - timedelta(seconds=ago)).isoformat(),))

    def test_a_clock_that_was_set_back_does_not_stop_the_slow_sources(self):
        root = self.project()
        (root / "research").mkdir()
        (root / "research/goal.json").write_text(json.dumps({"goal": "First"}))
        self.assertEqual(self.live()["folders"][0]["goal"]["text"], "First")
        (root / "research/goal.json").write_text(json.dumps({"goal": "Second"}))
        self.assertEqual(self.live()["folders"][0]["goal"]["text"], "First")     # not yet due
        with patch.object(time, "time", return_value=time.time() - 3600):
            if figures.day_of(time.time()) != self.feed.slow[str(root)]["day"]:
                self.skipTest("An hour earlier was another day")
            self.assertEqual(self.live()["folders"][0]["goal"]["text"], "Second")

    def test_what_was_read_on_another_day_is_not_shown(self):
        root = self.project()
        (root / "research").mkdir()
        (root / "research/goal.json").write_text(json.dumps({"goal": "Yesterday"}))
        (root / "plot.png").write_text("x")
        folder, = self.live()["folders"]
        self.assertTrue(folder["goal"] and folder["figure"])
        self.feed.slow[str(root)]["day"] = "2000-01-01"
        self.feed.live(lambda path: "k")        # this reading still has only what was read then
        self.feed.collector.join()
        folder, = self.feed.snapshot["folders"]
        self.assertEqual((folder["goal"], folder["figure"]), (None, None))
        self.feed.refresher.join()

    def test_slow_sources_are_read_at_most_every_thirty_seconds(self):
        self.project()
        with patch.object(figures, "newest", return_value=None) as newest:
            self.live()
            self.live()
        self.assertEqual(newest.call_count, 1)


class Problems(Base):
    def connected(self, root):
        real = live_feed.registry_query

        def query(db):
            found = real(db)
            found[str(root)]["connected"] = True
            return found
        patcher = patch.object(live_feed, "registry_query", query)
        patcher.start()
        self.addCleanup(patcher.stop)

    def issues(self):
        folder, = self.live()["folders"]
        return [(i["text"].split(" since")[0], i["do"]) for i in folder["issues"]
                if not i["text"].startswith("Approve the hooks")]

    def test_late_only_when_a_connected_folder_that_sends_is_ten_minutes_over(self):
        root = self.project()
        self.connected(root)
        self.schedule(root, 3600 + 500)
        self.assertEqual(self.issues(), [])
        self.schedule(root, 3600 + 700)
        self.assertEqual(self.issues(), [("Not sent", "send_now")])
        folder, = self.live()["folders"]
        self.assertAlmostEqual(folder["next"] - folder["sent"], 3600, delta=1)
        self.choice[root.name] = {"mode": "summary", "pending": "", "minutes": 60, "site": "paused"}
        self.assertEqual(self.issues(), [("Paused on the website", None)])
        self.choice[root.name] = {"mode": "off", "pending": "recording", "minutes": 60, "site": ""}
        self.assertEqual(self.issues(), [])

    def test_a_folder_that_was_just_switched_on_is_not_late_yet(self):
        root = self.project()
        self.connected(root)
        self.schedule(root, 90000)
        self.choice[root.name] = {"mode": "off", "pending": "", "minutes": 60, "site": ""}
        self.assertEqual(self.live()["off"], [root.name])
        del self.choice[root.name]
        self.assertEqual(self.issues(), [])

    def test_an_app_that_has_run_with_its_present_hook_is_not_waited_for(self):
        root = self.project()
        self.turn(root, -7200, -7100)  # the clock of this computer was ahead once
        self.turn(root, 10, 5)
        with hooks.store(root) as db, db:  # up to 4c55ae3 every choice of the apps did this
            db.execute("INSERT OR REPLACE INTO controls SELECT 'setup-start/claude',max(seq) FROM turns")
        settings = root / hooks.CONFIG["claude"]
        for age, waits in ((60, False), (1, True), (60, False)):
            with self.subTest(age=age):
                os.utime(settings, (time.time() - age,) * 2)
                self.assertEqual("Approve the hooks in Claude Code: /hooks" in json.dumps(self.live()), waits)
        settings.unlink()
        self.assertIn("Approve the hooks in Claude Code: /hooks", json.dumps(self.live()))

    def test_the_other_problems(self):
        root = self.project()
        folder, = self.live()["folders"]
        self.assertEqual([(i["do"], i["text"][:16]) for i in folder["issues"]],
                         [("connect", "Not connected ye"), (None, "Approve the hook")])
        self.turn(root, 10, 5)
        self.assertNotIn("Approve the hooks", json.dumps(self.live()))
        # On Summary, and once the website has a chat, its words are not here any more.
        with hooks.store(root) as db, db:
            db.execute("UPDATE turns SET question='',reply=NULL")
        self.assertNotIn("Approve the hooks", json.dumps(self.live()))
        with sender.workspace(root / sender.STATE) as (pub, host):
            pub.set_control(sender.AUTO_GRANT, "g")
            pub.set_control(sender.AUTO_WINDOW, "1")
            stamp = hooks.automatic_stamp(pub)
        with hooks.store(root) as db, db:
            for seq in (1, 2):
                db.execute("INSERT INTO controls VALUES (?,?)",
                           (f"auto-aside/{stamp}/{seq}", json.dumps(["relay_limit", "s"])))
        self.choice[root.name] = {"mode": "chat", "pending": "", "minutes": 60, "site": "lowered"}
        self.assertEqual(self.issues(), [("Chats stopped on the website", None),
                                         ("Not connected yet", "connect"),
                                         ("2 messages set aside", "aside")])
        data = self.feed.live(lambda p: "k", {str(root): "Folder unavailable."})
        self.feed.collector.join()
        data = self.feed.live(lambda p: "k", {str(root): "Folder unavailable."})
        self.assertEqual(data["folders"][0]["issues"][0], {"text": "Folder unavailable.", "do": "mode"})

    def test_a_folder_that_cannot_be_read_is_listed_with_its_problem(self):
        root = self.project()

        def peek(path):
            raise OSError("fictional")
        self.feed.peek = peek
        for text in ("Folder cannot be read", "Folder not found"):
            with self.subTest(text=text):
                data = self.live()
                self.assertEqual(data["off"], [])
                folder, = data["folders"]       # also when it is the only one
                self.assertEqual((folder["name"], folder["issues"]),
                                 ("pendulum-demo", [{"text": text, "do": "mode"}]))
            if text == "Folder cannot be read":
                root.rename(self.home / "moved")

    def test_chats_set_aside_in_an_earlier_sharing_period_count(self):
        root = self.project()
        with sender.workspace(root / sender.STATE) as (pub, host):
            pub.set_control(sender.AUTO_GRANT, "g")
            pub.set_control(sender.STAMPS, json.dumps(["g", "earlier-period"]))
            pub.set_control(sender.AUTO_WINDOW, "2")
            present = hooks.automatic_stamp(pub)
        with hooks.store(root) as db, db:
            for stamp, seq in (("earlier-period", 1), (present, 2), ("another-consent", 3)):
                db.execute("INSERT INTO controls VALUES (?,?)",
                           (f"auto-aside/{stamp}/{seq}", json.dumps(["relay_limit", "s"])))
        self.choice[root.name] = {"mode": "chat", "pending": "", "minutes": 60, "site": ""}
        self.assertIn(("2 messages set aside", "aside"), self.issues())

    def test_a_damaged_store_keeps_what_the_folder_showed_last(self):
        root = self.project()
        self.turn(root, 10, 5)
        self.choice[root.name] = {"mode": "chat", "pending": "", "minutes": 60, "site": ""}
        before, = self.live()["folders"]
        with sender.workspace(root / sender.STATE) as (pub, host):
            pub.set_control(sender.STAMPS, "not a list")
        folder, = self.live()["folders"]
        self.assertEqual((folder["name"], folder["chats"]), (before["name"], before["chats"]))

    def test_an_exclusive_sender_is_left_out(self):
        self.project()
        with sender.registry() as db:
            db.execute("CREATE TABLE desktop_basic_job(x)")
        data = self.live()
        self.assertEqual((data["folders"], data["off"]), ([], []))


class Locks(Base):
    def snapshot(self):
        return {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in self.home.rglob("*") if p.is_file()}

    def test_live_answers_at_once_while_everything_is_locked_and_keeps_the_last_data(self):
        root = self.project()
        self.turn(root, 30, 20)
        first = self.live()
        self.turn(root, 10, 5, chat="fictional-session-0002")   # a change that cannot be read while locked
        locked = []
        for path in (root / hooks.DB, root / sender.STATE / "lock.sqlite", root / sender.STATE / "publisher.sqlite", root / sender.STATE / "host.sqlite",
                     self.home / ".project-monitor-sender/registry.sqlite",
                     self.home / ".project-monitor-gui/selected.sqlite"):
            db = sqlite3.connect(path, isolation_level=None)
            db.execute("BEGIN EXCLUSIVE")
            locked.append(db)
        try:
            start = time.monotonic()
            data = self.feed.live(lambda p: "k")
            self.assertLess(time.monotonic() - start, .2)
            self.feed.collector.join()
            data = self.feed.live(lambda p: "k")
            self.assertEqual(data["folders"][0]["chats"], first["folders"][0]["chats"])
        finally:
            for db in locked:
                db.close()
        self.assertEqual(len(self.live()["folders"][0]["chats"]), 2)

    def test_a_slow_source_does_not_hold_the_answer(self):
        self.feed.peek = lambda root: time.sleep(1) or {"mode": "summary"}
        self.project(register=False)
        start = time.monotonic()
        self.assertIsNone(self.feed.live(lambda p: "k"))
        self.assertLess(time.monotonic() - start, .4)
        self.feed.collector.join()

    def test_reading_writes_nothing_and_creates_no_store(self):
        root = self.project()
        before = self.snapshot()
        self.live()
        self.assertEqual(self.snapshot(), before)
        for path in (root / hooks.DB, root / sender.STATE / "host.sqlite"):
            path.unlink()
        self.feed = live_feed.Feed(peek=self.peek)
        folder, = self.live()["folders"]
        self.assertEqual((folder["chats"], folder["latest"]), ([], None))
        self.assertFalse((root / hooks.DB).exists())
        self.assertFalse((root / sender.STATE / "host.sqlite").exists())

    def test_one_damaged_folder_does_not_empty_the_page(self):
        root = self.project()
        self.project("second")
        (root / hooks.DB).write_bytes(b"not a database")
        self.assertEqual(len(self.live()["folders"]), 2)


if __name__ == "__main__":
    unittest.main()
