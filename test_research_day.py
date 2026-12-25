"""The Research page's data and the two new requests, on a fictional installed project."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import conversation_hooks as hooks
import dashboard
import desktop_support as desktop
import exchange
import figure_days
import figures
import install_capture as installer
import live_feed
import project_timer
import research_day
from test_figure_days import png

KEY = "0" * 32


class Research(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(figure_days.wait_pictures)     # before the folder goes
        self.home = Path(tmp.name).resolve()
        env = patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
                         XDG_CACHE_HOME=str(self.home / ".cache"), LOCALAPPDATA=str(self.home / "local"))
        env.start()
        self.addCleanup(env.stop)
        self.modes = {}
        self.root = self.project("pendulum-demo", "chat")
        self.off = self.project("old-tests", "off")
        self.research = research_day.Research(lambda root: {"mode": self.modes[Path(root).name]})
        self.today = figures.day_of(time.time())

    def project(self, name, mode):
        root = self.home / name
        root.mkdir()
        self.modes[name] = mode
        command, env = desktop.git_command()
        subprocess.run([*command, "init", "-q", "--template=", "."], cwd=root, env=env, check=True)
        subprocess.run([sys.executable, "-I", "-B", str(Path(installer.__file__).resolve()),
                        "--install", "--project", name], cwd=root, capture_output=True, check=True)
        state = self.home / ".project-monitor-gui"
        state.mkdir(mode=0o700, exist_ok=True)
        with closing(sqlite3.connect(state / "selected.sqlite")) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS selected(root TEXT PRIMARY KEY, alias TEXT)")
            db.execute("INSERT INTO selected VALUES (?,?)", (str(root), name))
        return root

    def note(self, title, finding, step, decision="", root=None):
        root = root or self.root
        body = dict(title=title, question="Which one?", idea="Try it.", method="Fictional.", evidence="Numbers.",
                    limits="Small.", finding=finding, next=step)
        if decision:
            body["decision_needed"] = decision
        subprocess.run([sys.executable, "-I", "-B", str(root / ".project-monitor/codex_note.py"), "result",
                        "--chat", "claude-fictional"], input=json.dumps(body).encode(), cwd=root,
                       capture_output=True, check=True)

    def turn(self, chat, ago=0):
        asked = datetime.now(timezone.utc) - timedelta(days=ago)
        with hooks.store(self.root, create=True) as db, db:
            db.execute("INSERT INTO turns(client,chat,asked,question) VALUES ('codex',?,?,'')",
                       (chat, asked.isoformat()))

    def data(self, day=""):
        return self.research.data(day, lambda path: path[-8:])

    def test_a_day_with_notes_chats_and_figures(self):
        self.turn("one")
        self.turn("one")
        self.turn("two")
        self.turn("one", ago=3)
        self.note("First", "Compared three grid sizes and kept the middle one.", "Repeat with a longer horizon.",
                  "Keep the coarse grid?")
        self.note("Second", "Fixed the axis units.", "Draw it again.")
        (self.root / "grid_error.png").write_bytes(png())
        data = self.data()
        card, = data["projects"]                # the folder that is Off is not there
        self.assertEqual((card["name"], card["mode"], card["chats"]), ("pendulum-demo", "chat", 2))
        self.assertEqual(card["computers"], [live_feed.this_computer()])
        self.assertEqual([entry["text"] for entry in card["entries"]],
                         ["Compared three grid sizes and kept the middle one.", "Fixed the axis units."])
        self.assertEqual(set(card["entries"][0]), {"at", "computer", "app", "text"})
        self.assertEqual(card["entries"][0]["app"], "claude")
        self.assertEqual(card["next"]["text"], "Draw it again.")
        self.assertEqual(card["decision"]["text"], "Keep the coarse grid?")
        self.assertEqual([f["path"] for f in card["figures"]], ["grid_error.png"])
        self.assertEqual(card["folder"], f"pendulum-demo/selected_figures/{self.today}")
        self.assertEqual(data["days"][0], dict(day=self.today, chats=2, entries=2, figures=1))
        self.assertEqual([d["chats"] for d in data["days"]], [2, 1])
        earlier = self.data(data["days"][1]["day"])["projects"][0]
        self.assertEqual((earlier["chats"], earlier["entries"], earlier["figures"], earlier["next"]), (1, [], [], None))

    def test_a_request_of_codex_itself_is_no_chat_of_the_day(self):
        self.turn("one")
        with hooks.store(self.root) as db, db:
            for chat in ("one", "two"):
                db.execute("INSERT INTO turns(client,chat,asked,question,answered) VALUES ('codex',?,?,NULL,'')",
                           (chat, datetime.now(timezone.utc).isoformat()))
        data = self.data()
        self.assertEqual((data["projects"][0]["chats"], data["days"][0]["chats"]), (1, 1))

    def test_a_computer_that_sends_the_most_chats_may_have_had_more(self):
        at = int(time.time()) - 60
        for number, more in ((19, False), (20, True)):
            chats = [{"app": "codex", "busy": False, "at": at, "spans": [[at, at]]}] * number
            exchange.write_json(exchange.file_of(self.root), {"statuses": {"0": {
                "from": "a" * 16, "computer": "Linux lab", "day": self.today, "at": at, "goal": None, "chats": chats, "entries": []}}})
            data = self.data()
            self.assertEqual((data["projects"][0]["chats"], data["projects"][0]["more"], data["days"][0].get("more", False)),
                             (number, more, more))

    def test_a_day_before_the_recording_is_not_a_day_without_chats(self):
        def days():
            return [(d["day"], d["chats"]) for d in self.data()["days"]]
        noon = figures.midnight(self.today) + 12 * 3600
        for shade, ago in enumerate((4, 1)):
            (self.root / f"{ago}.png").write_bytes(png(shade=shade))
            os.utime(self.root / f"{ago}.png", (noon - ago * 86400,) * 2)
        four, two, one = (figures.day_of(noon - ago * 86400) for ago in (4, 2, 1))
        self.assertEqual(days(), [(self.today, 0), (one, None), (four, None)])
        self.turn("first", ago=2)
        self.assertEqual(days(), [(self.today, 0), (one, 0), (two, 1), (four, None)])
        self.assertEqual([self.data(of)["projects"][0]["chats"] for of in (one, two, four)], [0, 1, None])

    def test_not_recorded_with_two_folders(self):
        """One folder is recorded since four days ago, the other since yesterday. In the list a day is "Not recorded" only
        if it was before both, and each card says it for its own folder."""
        second = self.project("wing-model", "chat")
        noon = figures.midnight(self.today) + 12 * 3600
        five, two, one = (figures.day_of(noon - ago * 86400) for ago in (5, 2, 1))
        for shade, ago in enumerate((5, 2, 1)):
            (self.root / f"{ago}.png").write_bytes(png(shade=shade))
            os.utime(self.root / f"{ago}.png", (noon - ago * 86400,) * 2)
        for root, ago in ((self.root, 4), (second, 1)):
            with hooks.store(root, create=True) as db, db:
                db.execute("INSERT INTO turns(client,chat,asked,question) VALUES ('codex','a',?,'')",
                           ((datetime.now(timezone.utc) - timedelta(days=ago)).isoformat(),))
        listed = {d["day"]: d["chats"] for d in self.data()["days"]}
        self.assertEqual([listed[of] for of in (five, two, one)], [None, 0, 1])
        self.assertEqual({of: {card["name"]: card["chats"] for card in self.data(of)["projects"]} for of in (five, two, one)},
                         {five: {"pendulum-demo": None, "wing-model": None}, two: {"pendulum-demo": 0, "wing-model": None},
                          one: {"pendulum-demo": 0, "wing-model": 1}})

    def test_entries_stay_after_the_queue_dropped_its_text(self):
        self.note("First", "A finding that was sent.", "None")
        with closing(sqlite3.connect(self.root / ".project-monitor/.research-notes/publisher.sqlite")) as db, db:
            db.execute("UPDATE queue SET payload=NULL, accepted=1")
        card, = self.data()["projects"]
        self.assertEqual([entry["text"] for entry in card["entries"]], ["A finding that was sent."])
        self.assertIsNone(card["next"])
        self.assertEqual(live_feed.latest_note(live_feed.Sources(), self.root)["text"], "A finding that was sent.")

    def test_today_is_first_also_when_empty_and_the_page_goes_back_a_month(self):
        for ago in range(1, 70):
            self.turn("c", ago=ago)
        days = self.data()["days"]
        self.assertEqual(days[0], dict(day=self.today, chats=0, entries=0, figures=0))
        self.assertEqual((len(days), days[-1]["day"]), (30, figures.day_of(figures.midnight(self.today) + 43200 - 29 * 86400)))
        self.assertEqual([d["day"] for d in days], sorted((d["day"] for d in days), reverse=True))

    def session(self):
        class Api:
            ORIGIN = "https://example.invalid"
            GuiError = ValueError

            def list_folders(api):
                return [dict(path=str(root), alias=root.name, registered=False, connected=False, protected=False,
                             issue="") for root in (self.root, self.off)]
        session = dashboard.Session(Api(), research=self.research)
        session.handle({"action": "list"})
        return session, session.key_of(str(self.root)), session.key_of(str(self.off))

    def wait(self, session):
        session.finish()
        return session.handle({"action": "status"})

    def test_the_requests_of_the_service(self):
        (self.root / "a.png").write_bytes(png())
        (self.off / "b.png").write_bytes(png(shade=1))
        session, key, off = self.session()
        data = session.handle({"action": "research", "day": ""})
        card, = data["projects"]
        self.assertEqual(card["key"], key)
        ident = card["figures"][0]["id"]
        for bad in ({"action": "research"}, {"action": "research", "day": "yesterday"}):
            with self.assertRaises(dashboard.Problem):
                session.handle(bad)
        started = session.handle({"action": "save_figures", "key": key, "day": self.today, "keep": [ident], "drop": []})
        self.assertEqual(started["state"], "busy")
        self.assertEqual(self.wait(session)["message"], "1 saved")
        with self.assertRaises(dashboard.Problem):
            session.handle({"action": "save_figures", "key": off, "day": self.today, "keep": [], "drop": []})
        self.assertFalse((self.off / "selected_figures").exists())
        session.handle({"action": "save_figures", "key": key, "day": self.today, "keep": [ident],
                        "drop": ["x" * 20] * 2500})
        self.assertEqual(self.wait(session)["message"], "1 saved")
        opened = []
        with patch.object(dashboard, "launch", opened.append):
            session.handle({"action": "open", "what": "selected", "key": key, "day": self.today})
            session.handle({"action": "open", "what": "day_figure", "key": key, "day": self.today, "figure": ident})
            for bad in (dict(what="selected", key=key, day="../.."), dict(what="selected", key="x", day=self.today),
                        dict(what="day_figure", key=key, day=self.today, figure="nothing")):
                with self.assertRaises(dashboard.Problem):
                    session.handle(dict(bad, action="open"))
        self.assertEqual(opened, [str(self.root / "selected_figures" / self.today), str(self.root / "a.png")])

    def test_a_busy_list_is_an_error_and_not_an_empty_page(self):
        """The window gets "Busy, try again" and keeps what it shows, for the page and after a click on a figure."""
        (self.root / "a.png").write_bytes(png())
        session, key, _ = self.session()
        card, = session.handle({"action": "research", "day": ""})["projects"]
        sent, connect = [], sqlite3.connect
        service = SimpleNamespace(session=session, send=sent.append)
        opened = dict(action="open", what="day_figure", key=key, day=self.today, figure=card["figures"][0]["id"])
        with closing(connect(research_day.store_of(self.root) / "figures.sqlite")) as other, \
                patch.object(sqlite3, "connect", lambda *a, **k: connect(*a, **{**k, "timeout": .01})):
            other.execute("BEGIN EXCLUSIVE")
            for request in (dict(action="research", day=""), opened):
                dashboard.Service.answer(service, dict(request, id=7))
        self.assertEqual(sent, [{"id": 7, "error": "Busy, try again"}] * 2)

    def test_the_check_gives_the_figures_a_way_to_icloud(self):
        """Without it a figure that is only in iCloud would never come back."""
        calls = []
        with patch.object(research_day.Research, "shown", lambda _: [(self.root, "pendulum-demo", "chat")]), \
                patch.object(figure_days, "collect", lambda *args: calls.append(args)):
            research_day.collect(1000, fetch=print)
        self.assertEqual(calls, [(self.root, research_day.store_of(self.root), 1000, print)])

    def test_the_check_collects_the_folders_that_are_on(self):
        (self.root / "a.png").write_bytes(png())
        (self.off / "b.png").write_bytes(png(shade=1))
        with patch.object(live_feed, "peek", lambda root: {"mode": self.modes[Path(root).name]}), \
                patch.object(research_day.Research.__init__, "__defaults__",
                             (lambda root: {"mode": self.modes[Path(root).name]},)):
            project_timer.collect_figures()
        stores = list(research_day.stores().iterdir())
        self.assertEqual(stores, [research_day.store_of(self.root)])
        dashboard.forget_cache(dashboard.cache_folder())
        self.assertFalse(dashboard.cache_folder().exists())

    def test_the_figures_of_a_removed_folder_are_removed(self):
        (self.root / "a.png").write_bytes(png())
        session, key, _ = self.session()
        session.handle({"action": "research", "day": ""})
        store = research_day.store_of(self.root)
        self.assertTrue(store.is_dir())
        removed = []
        with patch.object(figure_days, "remove", removed.append), \
                patch.object(session.api, "perform", lambda *a, **k: "Removed", create=True):
            session.review = ("r", None)
            session.handle({"action": "remove", "key": key, "confirmed": True, "review": "r", "purge": False,
                            "phrase": "REMOVE"})
            self.wait(session)
        self.assertEqual(removed, [store])

    def test_cleaning_passes_odd_entries_and_empties_a_folder_that_is_off(self):
        (self.root / "a.png").write_bytes(png())
        research_day.stores().mkdir(parents=True)
        (research_day.stores() / ".DS_Store").write_bytes(b"x")
        self.research.collect(time.time())
        store = research_day.store_of(self.root)
        for part in ("copies", "open", "pictures"):
            (store / part).mkdir(exist_ok=True)
        self.modes["pendulum-demo"] = "off"
        self.research.collect(time.time() + 8 * 86400)
        self.assertEqual([part for part in ("copies", "open", "pictures") if (store / part).exists()], [])

    def test_the_check_collects_after_a_sending_that_failed(self):
        calls = []

        def fail(*args, **kwargs):
            raise RuntimeError("no network")
        argv = ["project_timer.py", "--tick", "a", "b", "c", "d"]
        with patch.object(sys, "argv", argv), patch.object(project_timer, "tick", fail), \
                patch.object(research_day, "collect", lambda **more: calls.append(more)):
            for system in ("darwin", "linux"):
                with patch.object(project_timer, "PLATFORM", system), patch.object(project_timer, "fetch_from_icloud"), \
                        self.assertRaises(SystemExit):
                    project_timer.main()
        self.assertEqual(calls, [{"fetch": project_timer.bring_back}, {"fetch": None}])

    def test_the_check_goes_on_when_the_figures_fail(self):
        calls = []

        def fail(*args, **kwargs):
            calls.append("figures")
            raise RuntimeError("broken")
        argv = ["project_timer.py", "--tick", "a", "b", "c", "d"]
        with patch.object(sys, "argv", argv), patch.object(project_timer, "tick", lambda *a, **k: calls.append(1)), \
                patch.object(research_day, "collect", fail):
            project_timer.main()
        self.assertEqual(calls, [1, "figures"])
        with patch.object(figure_days, "collect", fail):
            self.research.collect(time.time())
        self.assertEqual(calls, [1, "figures", "figures"])


if __name__ == "__main__":
    unittest.main()
