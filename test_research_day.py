"""The Research page's data and the two new requests, on a fictional installed project."""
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

sys.path.insert(0, str(Path(__file__).resolve().parent))
import conversation_hooks as hooks
import dashboard
import desktop_support as desktop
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
        with sqlite3.connect(state / "selected.sqlite") as db:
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

    def test_entries_stay_after_the_queue_dropped_its_text(self):
        self.note("First", "A finding that was sent.", "None")
        with sqlite3.connect(self.root / ".project-monitor/.research-notes/publisher.sqlite") as db:
            db.execute("UPDATE queue SET payload=NULL, accepted=1")
        card, = self.data()["projects"]
        self.assertEqual([entry["text"] for entry in card["entries"]], ["A finding that was sent."])
        self.assertIsNone(card["next"])
        self.assertEqual(live_feed.latest_note(live_feed.Sources(), self.root)["text"], "A finding that was sent.")

    def test_today_is_first_also_when_empty_and_at_most_sixty_days(self):
        for ago in range(1, 70):
            self.turn("c", ago=ago)
        days = self.data()["days"]
        self.assertEqual(days[0], dict(day=self.today, chats=0, entries=0, figures=0))
        self.assertEqual(len(days), 60)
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
                patch.object(research_day, "collect", lambda: calls.append(1)):
            with self.assertRaises(SystemExit):
                project_timer.main()
        self.assertEqual(calls, [1])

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
