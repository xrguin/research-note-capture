"""The service behind the window, with a stand-in for gui_actions and temporary homes. No network, no port.

The last class runs the real service with the real window, hidden. It needs window.py and, on macOS, the
helper of the design folder that keeps a window off the screen. Elsewhere it is skipped.
"""
import ctypes
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import call, patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import dashboard
import lifecycle_install
import setup_desktop

A, B = "a" * 32, "b" * 32
ORIGIN = "https://monitor.invalid"


class GuiError(ValueError):
    pass


class API:
    """Records what the service asks gui_actions to do."""
    GuiError = GuiError
    ORIGIN = ORIGIN

    def __init__(self, root):
        self.rows = [dict(path=str(root), alias="pendulum", registered=True, connected=True, protected=False,
                          issue="", name=root.name, mode="summary")]
        self.calls, self.slow, self.answers = [], 0, {}
        self.gate = threading.Event()
        self.gate.set()

    def list_folders(self):
        time.sleep(self.slow)
        return [dict(row) for row in self.rows]

    def suggestions(self, root):
        return {"alias": root.name}

    def perform(self, action, root, **opts):
        self.calls.append((action, root, opts))
        self.gate.wait(10)
        if isinstance(self.answers.get(action), Exception):
            raise self.answers[action]
        return self.answers.get(action, "Done.")


class Feed:
    sources = SimpleNamespace(read=lambda *a: {})

    def __init__(self):
        self.data = None

    def live(self, key_of, issues):
        if self.data is None:
            return None
        return dict(self.data, folders=[dict(f, key=key_of(f["path"])) for f in self.data["folders"]])


class Base(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="pm-service-test-")
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.root = self.home / "pendulum-demo"
        self.root.mkdir()
        self.other = self.home / "second"
        self.other.mkdir()
        env = patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
                         LOCALAPPDATA=str(self.home / "local"), XDG_CACHE_HOME=str(self.home / "cache"))
        env.start()
        self.addCleanup(env.stop)
        self.api = API(self.root)
        self.feed = Feed()
        self.session = dashboard.Session(self.api, feed=self.feed)

    def key(self):
        return self.session.handle({"action": "list"})["rows"][0]["key"]

    def done(self, message=None):
        if message:
            self.assertEqual(self.session.handle(message)["state"], "busy")
        self.session.finish()
        return self.session.handle({"action": "status"})


class Requests(Base):
    def test_new_actions_pass_their_fields_and_refuse_others(self):
        key = self.key()
        good = [("mode", {"mode": "off"}, {"mode": "off", "waiting": None}),
                ("mode", {"mode": "summary", "waiting": "delete"}, {"mode": "summary", "waiting": "delete"}),
                ("interval", {"minutes": 60}, {"minutes": 60}), ("send_now", {}, {}),
                ("clear_text", {"count": 12}, {"count": 12}),
                ("apps", {"clients": "claude"}, {"clients": "claude"})]
        for action, fields, opts in good:
            with self.subTest(action=action, fields=fields):
                message = dict(action=action, key=key, confirmed=True, **fields)
                self.assertEqual(self.done(message), {"state": "done", "message": "Done."})
                self.assertEqual(self.api.calls[-1], (action, self.root, opts))
        calls = len(self.api.calls)
        bad = [dict(action=a, key=key, confirmed=True, **f) for a, f in
               (("mode", {"mode": "full"}), ("mode", {"mode": "chat", "waiting": "no"}), ("mode", {}),
                ("mode", {"mode": "off", "path": "/"}), ("interval", {"minutes": 4}),
                ("interval", {"minutes": 10081}), ("interval", {"minutes": "60"}), ("interval", {"minutes": True}),
                ("send_now", {"extra": 1}), ("clear_text", {"count": -1}), ("clear_text", {"count": "1"}),
                ("apps", {"clients": "cursor"}), ("apps", {}), ("pick", {}), ("close", {}),
                ("cancel_pick", {}), ("attach_document", {}))]
        bad += [dict(action="send_now", key="unknown", confirmed=True), dict(action="send_now", key=key),
                dict(action="send_now", key=key, confirmed=1), {"action": 3}, []]
        for message in bad:
            with self.subTest(message=message), self.assertRaises(dashboard.Problem):
                self.session.handle(message)
        self.assertEqual(len(self.api.calls), calls)

    def test_a_recording_ends_while_another_action_works(self):
        key = self.key()
        ask = dict(action="halt", key=key, confirmed=True)
        with patch.object(dashboard.folder_mode, "halt") as halt:
            self.assertEqual(self.session.handle(ask), {})
            self.api.gate.clear()
            self.addCleanup(self.api.gate.set)
            self.session.handle(dict(action="send_now", key=key, confirmed=True))
            with self.assertRaisesRegex(dashboard.Problem, "Still working"):
                self.session.handle(dict(action="mode", key=key, mode="off", confirmed=True))
            with self.session.serial:       # a list or a preview that takes long
                self.assertEqual(self.session.handle(ask), {})
            self.assertEqual(halt.mock_calls, [call(self.root)] * 2)
            for wrong in (dict(key="unknown"), dict(key=None), dict(confirmed=1), dict(mode="off")):
                with self.subTest(wrong), self.assertRaises(dashboard.Problem):
                    self.session.handle(dict(ask, **wrong))
            # The pause could bring files of a folder back that is being removed. Other folders are not concerned.
            for action, leaving, refused in (("remove", self.root, True), ("forget", self.root, True), ("uninstall", None, True),
                                             ("remove", self.other, False), ("forget", self.other, False)):
                with self.subTest(action, refused=refused), patch.dict(self.session.task, action=action), \
                        patch.object(self.session, "leaving", leaving):
                    before = halt.call_count
                    if refused:
                        with self.assertRaisesRegex(dashboard.Problem, "Still working"):
                            self.session.handle(ask)
                    else:
                        self.session.handle(ask)
                    self.assertEqual(halt.call_count, before + (not refused))
            halt.side_effect = ValueError("/private/path")
            with self.assertRaisesRegex(dashboard.Problem, "^That did not work. Try again.$"):
                self.session.handle(ask)

    def test_a_question_about_waiting_chats_and_errors_reach_the_window(self):
        key = self.key()
        off = dict(action="mode", key=key, mode="off", confirmed=True)
        self.api.answers["mode"] = {"ask": {"waiting": 3}}
        self.assertEqual(self.done(off), {"state": "done", "ask": {"waiting": 3}})
        self.api.answers["mode"] = GuiError("The folder stays on Chat.")
        self.assertEqual(self.done(off), {"state": "done", "error": "The folder stays on Chat."})
        self.api.answers["mode"] = RuntimeError("/private/path")
        self.assertNotIn("/private", self.done(off)["error"])

    def test_only_the_dialog_path_can_be_added_and_the_folder_is_checked(self):
        self.key()
        for path in (str(self.home), str(HERE), str(self.home / "missing"), "second", str(HERE.parent)):
            with self.subTest(path=path):
                self.assertIn("error", self.done({"action": "picked", "path": path}))
                self.assertIsNone(self.session.pick)
        for message in ({"action": "picked"}, {"action": "picked", "path": 1},
                        {"action": "picked", "path": str(self.other), "extra": 1}):
            with self.subTest(message=message), self.assertRaises(dashboard.Problem):
                self.session.handle(message)

        def pick():
            result = self.done({"action": "picked", "path": str(self.other)})
            self.assertEqual((result["picked"]["name"], result["picked"]["alias"]), ("second", "second"))
            return result["picked"]["key"]
        setup = dict(action="setup", clients="claude", alias="second", match=False, confirmed=True)
        for bad in (dict(share=False), dict(match=1), dict(alias="no space"), dict(confirmed=False),
                    dict(clients="x")):
            with self.subTest(bad=bad), self.assertRaises(dashboard.Problem):
                self.session.handle(dict(setup, key=pick(), **bad))
        key = pick()
        self.other.rename(self.home / "moved")
        self.other.mkdir()
        with self.assertRaisesRegex(dashboard.Problem, "changed"):
            self.session.handle(dict(setup, key=key))
        key = pick()
        self.done(dict(setup, key=key))
        action, root, opts = self.api.calls[-1]
        self.assertEqual((action, root, opts["origin"], opts["match"]), ("setup", self.other, ORIGIN, False))
        self.assertNotIn("share", opts)
        with self.assertRaises(dashboard.Problem):
            self.session.handle(dict(setup, key=key))

    def test_a_folder_inside_the_application_or_behind_a_link_cannot_be_picked(self):
        link = self.home / "link"
        link.symlink_to(self.other, target_is_directory=True)
        for path in (HERE / "labpilot", link):
            with self.subTest(path=path):
                self.assertTrue(path.is_dir())
                self.assertEqual(self.done({"action": "picked", "path": str(path)}),
                                 {"state": "done", "error": "Choose another folder."})
                self.assertIsNone(self.session.pick)

    def test_status_is_answered_while_a_store_of_figures_is_deleted(self):
        deleting, release = threading.Event(), threading.Event()

        def remove(store):
            deleting.set()
            release.wait(5)
        self.session.task = {"state": "busy", "action": "remove"}
        with patch.object(dashboard.figure_days, "remove", remove):
            worker = threading.Thread(target=self.session.run, args=("remove", self.root, {}))
            worker.start()
            self.assertTrue(deleting.wait(5))
            start = time.monotonic()
            self.assertEqual(self.session.handle({"action": "status"})["state"], "busy")
            self.assertLess(time.monotonic() - start, .5)
            release.set()
            worker.join(5)
        self.assertEqual(self.session.handle({"action": "status"}), {"state": "done", "message": "Done."})

    def test_keys_are_the_same_in_the_list_and_in_live_and_open_takes_only_reported_things(self):
        figure = self.root / "plot.png"
        figure.write_bytes(b"x")
        with self.assertRaisesRegex(dashboard.Problem, "Loading…"):
            self.session.handle({"action": "live"})
        self.feed.data = {"folders": [{"path": str(self.root), "figure": {"path": str(figure)}}], "off": []}
        live = self.session.handle({"action": "live"})["folders"][0]
        row = self.session.handle({"action": "list"})["rows"][0]
        self.assertEqual(live["key"], row["key"])
        opened = []
        ask = lambda what, key: self.session.handle({"action": "open", "what": what, "key": key})
        with patch.object(dashboard, "launch", opened.append):
            for what, key in (("folder", row["key"]), ("figure", row["key"]), ("website", ""), ("setup", ""),
                              ("website", row["key"])):
                self.assertEqual(ask(what, key), {})
            self.assertEqual(opened, [str(self.root), str(figure), ORIGIN, ORIGIN + "/settings#pair",
                                      ORIGIN + "/settings"])
            figure.unlink()
            figure.symlink_to(self.home / "elsewhere")
            for what, key in (("figure", row["key"]), ("folder", "unknown"), ("figure", ""), ("website", "x"),
                              ("path", row["key"])):
                with self.subTest(what=what, key=key), self.assertRaises(dashboard.Problem):
                    ask(what, key)
            with self.assertRaises(dashboard.Problem):
                self.session.handle({"action": "open", "what": "folder", "key": row["key"], "path": "/"})
        self.assertEqual(len(opened), 5)

    def test_status_cancel_and_live_answer_during_a_slow_list(self):
        self.feed.data = {"folders": [], "off": []}
        self.api.slow = 1
        listing = threading.Thread(target=self.session.handle, args=({"action": "list"},))
        listing.start()
        time.sleep(.1)
        start = time.monotonic()
        self.assertEqual(self.session.handle({"action": "status"}), {"state": "idle"})
        self.session.handle({"action": "live"})
        self.assertLess(time.monotonic() - start, .2)
        self.assertTrue(listing.is_alive())
        listing.join()

    def test_the_setup_probe_is_used_once_and_an_upgrade_allows_only_list_and_ready(self):
        with patch.dict(os.environ, {"PROJECT_MONITOR_SETUP_PROBE": "fictional-probe"}):
            session = dashboard.Session(self.api, feed=self.feed)
            self.assertNotIn("PROJECT_MONITOR_SETUP_PROBE", os.environ)
        session.instance = A
        runtime = self.home / "runtime"
        runtime.mkdir()
        (runtime / lifecycle_install.RECEIPT).write_text(json.dumps({"instance": A}))
        with patch.object(lifecycle_install, "location", return_value=runtime), \
                patch.object(setup_desktop, "confirm_ready") as confirm:
            with self.assertRaises(dashboard.Problem):
                session.handle({"action": "ready"})
            self.assertTrue(session.handle({"action": "list"})["setupProbe"])
            (runtime.parent / ".upgrading").touch()
            with self.assertRaisesRegex(dashboard.Problem, "Setup is running"):
                session.handle({"action": "picked", "path": str(self.other)})
            self.assertTrue(session.handle({"action": "list"})["setupProbe"])
            with self.assertRaises(dashboard.Problem):
                session.handle({"action": "ready", "extra": True})
            self.assertEqual(session.handle({"action": "ready"}), {})
            confirm.assert_called_once_with(A, "fictional-probe")
            self.assertFalse(session.handle({"action": "list"})["setupProbe"])
            with self.assertRaises(dashboard.Problem):
                session.handle({"action": "ready"})
            (runtime / lifecycle_install.RECEIPT).write_text(json.dumps({"instance": B}))
            with self.assertRaisesRegex(dashboard.Problem, "installation changed"):
                session.handle({"action": "list"})
            (runtime / lifecycle_install.RECEIPT).unlink()
            with self.assertRaisesRegex(dashboard.Problem, "Not available right now"):
                session.handle({"action": "list"})


class Pipe:
    """A window that is only two pipes."""

    def __init__(self):
        down, up = os.pipe(), os.pipe()
        self.stdin, self.stdout = os.fdopen(down[1], "wb"), os.fdopen(up[0], "rb")
        self.requests, self.replies = os.fdopen(up[1], "wb"), os.fdopen(down[0], "rb")
        self.number = 0

    def ask(self, action, **fields):
        self.number += 1
        self.requests.write(json.dumps(dict(id=self.number, action=action, **fields)).encode() + b"\n")
        self.requests.flush()
        return self.number

    def read(self):
        line = self.replies.readline()
        return json.loads(line) if line else None

    def reply(self, number):
        while message := self.read():
            if message.get("id") == number:
                return message
        raise AssertionError("The service ended without an answer")

    def close(self):
        self.requests.close()

    def poll(self):
        return 0

    def wait(self, timeout=None):
        return 0


class Ends(Base):
    def start(self, folder=None):
        self.window = Pipe()
        self.service = dashboard.Service(self.session, self.window, folder)
        self.thread = threading.Thread(target=self.service.run, args=({"version": "24"},), daemon=True)
        self.thread.start()

        def stop():
            self.api.gate.set()
            if not self.window.requests.closed:
                self.window.close()
            self.thread.join(5)
            self.window.replies.close()
            self.window.stdout.close()
        self.addCleanup(stop)
        self.assertEqual(self.window.read(), {"hello": {"version": "24"}})
        return self.window

    def row(self):
        return self.window.reply(self.window.ask("list"))["data"]["rows"][0]["key"]

    def test_status_is_answered_while_the_list_takes_long(self):
        window = self.start()
        self.api.slow = 1
        listing, start = window.ask("list"), time.monotonic()
        status = window.ask("status")
        self.assertEqual(window.read()["id"], status)
        self.assertLess(time.monotonic() - start, .5)
        self.assertIn("rows", window.reply(listing)["data"])

    def test_closing_finishes_the_action_and_the_requests_that_came_before(self):
        window = self.start()
        key = self.row()
        self.api.gate.clear()
        self.api.slow = 1
        window.ask("list")
        time.sleep(.2)
        window.ask("mode", key=key, mode="off", confirmed=True)     # waits behind the list
        window.close()
        time.sleep(1.6)
        self.assertTrue(self.thread.is_alive())
        self.assertEqual([c[0] for c in self.api.calls], ["mode"])
        self.api.gate.set()
        self.thread.join(5)
        self.assertFalse(self.thread.is_alive())
        self.assertEqual(self.session.task, {"state": "done", "message": "Done."})

    def pairing(self, approve):
        shown = threading.Event()
        seen = []

        def perform(action, root, *, origin, match, pairing, cancel):
            try:
                pairing("fictional-code")
                shown.set()
                if approve:
                    pairing(None)
                    approve.wait(5)
                else:
                    cancel.wait(5)
                seen.append(cancel.is_set())
            finally:
                shown.set()
            return "Connected."
        self.api.perform = perform
        window = self.start()
        window.reply(window.ask("connect", key=self.row(), match=False, confirmed=True))
        self.assertTrue(shown.wait(5))
        window.close()
        time.sleep(.3)
        if approve:
            approve.set()
        self.thread.join(5)
        self.assertFalse(self.thread.is_alive())
        return seen

    def test_closing_cancels_an_open_pairing(self):
        self.assertEqual(self.pairing(None), [True])

    def test_closing_does_not_cancel_an_approved_enrollment(self):
        self.assertEqual(self.pairing(threading.Event()), [False])

    def test_no_pairing_is_shown_after_the_window_is_gone(self):
        self.session.task = {"state": "busy"}
        self.session.hang_up()
        with self.assertRaises(dashboard.Problem):
            self.session.pairing("fictional-code")
        self.assertTrue(self.session.cancel.is_set())

    def test_after_an_uninstall_one_more_answer_and_the_end(self):
        window = self.start()
        review = window.reply(window.ask("list"))["data"]["review"]
        self.session.removal = ("approval", "", True, {})
        window.reply(window.ask("uninstall", confirmed=True, review=review, purge=True, clear=True,
                                phrase="UNINSTALL", approval="approval"))
        self.session.finish()
        self.assertTrue(window.reply(window.ask("status"))["data"]["uninstalled"])
        self.assertIsNone(window.read())        # the service ends first, the window sees the end of the pipe
        self.thread.join(5)
        self.assertFalse(self.thread.is_alive())

    def test_a_changed_installation_ends_the_service_after_the_action(self):
        state = ["current"]
        self.session.installation_state = lambda: state[0]
        window = self.start()
        key = self.row()
        self.api.gate.clear()
        window.reply(window.ask("send_now", key=key, confirmed=True))
        state[0] = "changed"
        time.sleep(.5)
        self.assertTrue(self.thread.is_alive())
        start = time.monotonic()        # until the action is done, the service goes on answering
        self.assertIn("Still working", window.reply(window.ask("list"))["error"])
        self.assertLess(time.monotonic() - start, 1)
        self.api.gate.set()
        self.thread.join(5)
        self.assertFalse(self.thread.is_alive())
        self.assertIsNone(window.read())

    def held(self):
        """An event that a slow stand-in waits for. It is set at the end, whatever happens."""
        release = threading.Event()
        self.addCleanup(release.set)
        return release

    def replies(self, window, *numbers):
        start = time.monotonic()
        found = {}
        while len(found) < len(numbers):
            message = window.read()
            self.assertIn(message["id"], numbers)
            found[message["id"]] = message
        self.assertLess(time.monotonic() - start, 1)
        return found

    def test_status_and_live_are_answered_while_something_is_opened(self):
        self.feed.data = {"folders": [], "off": []}
        release, opening = self.held(), threading.Event()

        def launch(target):
            opening.set()
            release.wait(4)
        with patch.object(dashboard, "launch", launch):
            window = self.start()
            opened = window.ask("open", what="website", key="")
            self.assertTrue(opening.wait(5))
            self.replies(window, window.ask("status"), window.ask("live"))
            release.set()
            self.assertEqual(window.reply(opened)["data"], {})

    def test_neither_status_nor_live_nor_off_waits_for_the_research_page(self):
        self.feed.data = {"folders": [], "off": []}
        release, reading = self.held(), threading.Event()

        def read(day, key_of):
            reading.set()
            release.wait(4)
            return {"folders": []}
        window = self.start()
        key = self.row()
        with patch.object(self.session.research, "data", read):
            page = window.ask("research", day="2026-12-23")
            self.assertTrue(reading.wait(5))
            self.replies(window, window.ask("status"), window.ask("live"))
            off = window.ask("mode", key=key, mode="off", confirmed=True)
            self.assertEqual(self.replies(window, off)[off]["data"]["state"], "busy")
            release.set()
            self.assertIn("data", window.reply(page))

    def test_after_the_end_nothing_starts(self):
        window = self.start()
        key = self.row()
        window.close()
        self.thread.join(5)
        self.assertFalse(self.thread.is_alive())
        with self.assertRaisesRegex(dashboard.Problem, "closing"):
            self.session.handle({"action": "send_now", "key": key, "confirmed": True})
        self.assertEqual(self.api.calls, [])

    def test_a_start_after_the_window_closed_is_not_taken_by_the_old_service(self):
        folder = dashboard.cache_folder()
        _, lock = dashboard.one_window(folder, "")
        self.addCleanup(lock.close)
        window = self.start(folder)
        self.api.slow = 2.5     # a request from before the end is still worked on
        window.ask("list")
        time.sleep(.2)
        window.close()
        time.sleep(.3)
        with self.assertRaisesRegex(dashboard.Problem, "still finishing"):
            dashboard.one_window(folder, "", patience=1)

    def test_a_line_over_the_limit_is_not_a_request(self):
        window = self.start()

        def send(number, length):
            line = json.dumps({"id": number, "action": "status"}).encode()
            window.requests.write(line + b" " * (length - len(line) - 1) + b"\n")
            window.requests.flush()
        send(1, dashboard.MAX_LINE + 1)
        send(2, 3 * dashboard.MAX_LINE)
        send(3, dashboard.MAX_LINE)
        self.assertEqual(window.read()["id"], 3)

    def test_the_old_window_closes_when_setup_opens_a_new_one(self):
        folder = dashboard.cache_folder()
        _, lock = dashboard.one_window(folder, "")
        self.addCleanup(lock.close)
        marker = self.home / ".project-monitor-gui/.upgrading"
        for setup, messages in ((True, [{"event": "close"}, None]), (False, [None])):
            with self.subTest(setup=setup):
                if setup:
                    marker.mkdir(parents=True)      # without an owner file it always counts
                else:
                    marker.rmdir()
                window = self.start(folder)
                (folder / dashboard.QUIT).touch()
                self.assertEqual([window.read() for _ in messages], messages)
                self.thread.join(5)
                (folder / dashboard.QUIT).unlink()

    def test_the_old_window_also_closes_when_its_action_outlasts_setup(self):
        folder = dashboard.cache_folder()
        _, lock = dashboard.one_window(folder, "")
        self.addCleanup(lock.close)
        marker = self.home / ".project-monitor-gui/.upgrading"
        marker.mkdir(parents=True)
        window = self.start(folder)
        self.api.gate.clear()
        window.reply(window.ask("send_now", key=self.row(), confirmed=True))
        (folder / dashboard.QUIT).touch()
        time.sleep(.5)
        marker.rmdir()      # Setup waited a minute for this window, opened its own and ended
        self.api.gate.set()
        self.assertEqual([window.read(), window.read()], [{"event": "close"}, None])

    def test_a_second_start_brings_the_window_forward(self):
        folder = dashboard.cache_folder()
        go, lock = dashboard.one_window(folder, "")
        self.addCleanup(lock.close)
        self.assertTrue(go)
        window = self.start(folder)
        start = time.monotonic()
        self.assertEqual(dashboard.one_window(folder, ""), (False, None))
        self.assertEqual(window.read(), {"event": "raise"})
        self.assertLess(time.monotonic() - start, 1)
        self.assertFalse((folder / "raise").exists())

    def test_a_start_by_setup_ends_the_old_service_and_takes_its_place(self):
        folder = dashboard.cache_folder()
        _, lock = dashboard.one_window(folder, "")
        window = self.start(folder)
        key = self.row()
        self.api.gate.clear()
        window.reply(window.ask("send_now", key=key, confirmed=True))

        def old():      # what serve() does: the lock is free only after the service ended
            self.thread.join()
            lock.close()
        threading.Thread(target=old, daemon=True).start()
        threading.Timer(.6, self.api.gate.set).start()
        start = time.monotonic()
        go, taken = dashboard.one_window(folder, "fictional-probe")
        self.addCleanup(taken.close)
        self.assertTrue(go)
        self.assertGreater(time.monotonic() - start, .5)        # the action was not cut off
        self.assertFalse((folder / "quit").exists())

    def test_the_lock_of_a_killed_owner_is_taken_over(self):
        folder = dashboard.cache_folder()
        code = ("import sys,time; sys.path.insert(0,sys.argv[1]); import dashboard; "
                "go,lock=dashboard.one_window(dashboard.cache_folder(),''); print('held',flush=True); time.sleep(30)")
        owner = subprocess.Popen([sys.executable, "-I", "-B", "-c", code, str(HERE)], stdout=subprocess.PIPE)
        self.addCleanup(owner.stdout.close)
        self.assertEqual(owner.stdout.readline().strip(), b"held")
        self.assertIsNone(dashboard.try_lock(folder / "window.lock"))
        owner.kill()
        owner.wait()
        go, lock = dashboard.one_window(folder, "")
        self.addCleanup(lock.close)
        self.assertTrue(go)

    def test_the_cache_folder_goes_with_an_uninstall_and_foreign_files_stay(self):
        folder = dashboard.cache_folder()
        _, lock = dashboard.one_window(folder, "")
        lock.close()
        (folder / "raise").touch()
        dashboard.forget_cache(folder)
        self.assertFalse(folder.exists())
        folder.mkdir(parents=True)
        (folder / "other").touch()
        dashboard.forget_cache(folder)
        self.assertTrue((folder / "other").exists())


@unittest.skipIf(os.name == "nt", "Stand-in interpreters are shell scripts")
class WindowPython(Base):
    def interpreter(self, name, version, wait=0):
        path = self.home / name
        path.write_text(f"#!/bin/sh\nsleep {wait}\necho {version}\n" if version else "#!/bin/sh\nexit 1\n")
        path.chmod(0o755)
        return str(path)

    def choose(self, *pythons, own="8.6.12"):
        with patch.object(sys, "platform", "darwin"), patch.object(sys, "executable", self.interpreter("own", own)), \
                patch.object(dashboard, "PYTHONS", (str(self.home / "python3.*"),)):
            return dashboard.window_python()

    def test_the_newest_tk_wins_and_an_old_one_is_marked(self):
        self.assertEqual(self.choose(), (str(self.home / "own"), True))
        self.interpreter("python3.9", "8.6.12")
        newest = self.interpreter("python3.14", "9.0.5")
        self.interpreter("python3.13", "8.6.16")
        self.interpreter("python3.12-config", "9.9.9")
        self.interpreter("python3.11", "")          # no tkinter
        self.assertEqual(self.choose(), (newest, False))
        Path(newest).unlink()
        self.assertEqual(self.choose(), (str(self.home / "python3.13"), False))

    def test_an_interpreter_that_hangs_is_left_out(self):
        self.interpreter("python3.14", "9.0.5", wait=30)
        start = time.monotonic()
        self.assertEqual(self.choose(own="8.6.13"), (str(self.home / "own"), False))
        self.assertLess(time.monotonic() - start, 7)

    def test_other_systems_use_their_own_python(self):
        with patch.object(sys, "platform", "linux"):
            self.assertEqual(dashboard.window_python(), (sys.executable, False))
        with patch.object(dashboard, "window_python", return_value=("python", False)):
            self.assertEqual(dashboard.window_command()[0], ["python", "-I", "-B", str(HERE / "window.py")])


# The service as its own process, with the real gui_actions, a temporary home and a stand-in for the new actions.
SERVICE = r'''
import json, os, subprocess, sys, time
from pathlib import Path
code, home, script = sys.argv[1:4]
assert Path(home) == Path.home()
sys.path.insert(0, code)
import dashboard, gui_actions as gui, live_feed

def mode_of(root):
    paused = (root / "paused").exists()
    return dict(mode="off" if paused else "summary", pending="", minutes=60, site="")

real_list, real_perform = gui.list_folders, gui.perform
def list_folders():
    rows = real_list()
    for row in rows:
        root = Path(row["path"])
        row.update(name=root.name, waiting=0, old_text=0, modes=["off", "summary"], **mode_of(root))
    return rows
def perform(action, root, **opts):
    if action == "mode":
        time.sleep(float(os.environ.get("PM_TEST_SLOW", "0")))
        (root / "paused").touch() if opts["mode"] == "off" else (root / "paused").unlink(missing_ok=True)
        (Path(home) / "changed").write_text(opts["mode"])
        return root.name + " is " + opts["mode"] + "."
    return real_perform(action, root, **opts)
gui.list_folders, gui.perform = list_folders, perform
live_feed.Feed.__init__.__defaults__ = (mode_of,)
window = [os.environ["PM_TEST_WINDOW_PYTHON"], "-I", "-B", script, code, home]
dashboard.launch = lambda target: None
dashboard.serve(gui, command=(window, False))
'''

# The real window. The first import makes every window and dialog of this process transparent and lets the real
# clicks of the person at this computer through. Without that helper nothing is opened.
WINDOW = r'''
import json, os, sys, threading, time, traceback
from pathlib import Path
code, home = sys.argv[1:3]
sys.path.insert(0, os.environ["PM_TEST_PICTURE"])
try:
    import hidden
except Exception:
    traceback.print_exc()
    (Path(home) / "no-helper").touch()
    sys.exit(77)
import tkinter as tk
from tkinter import filedialog, messagebox

def forbidden(*args, **options):
    raise AssertionError("A test must not open a menu or a dialog of the system")
tk.Menu.tk_popup = tk.Menu.post = forbidden
for module in (filedialog, messagebox):
    for name in dir(module):
        if name.startswith(("ask", "show")):
            setattr(module, name, forbidden)
watchdog = threading.Timer(90, os._exit, (9,))      # nothing stays behind, whatever goes wrong
watchdog.daemon = True
watchdog.start()
sys.path.insert(0, code)
import window

started = float(os.environ.get("PM_TEST_STARTED", "0"))
seen = {"raised": 0, "pid": os.getpid(), "tk": "", "errors": [], "notices": []}
def save():
    path = Path(home) / ("window-" + os.environ.get("PM_TEST_NAME", "one") + ".json")
    path.with_suffix(".part").write_text(json.dumps(seen))
    path.with_suffix(".part").replace(path)

link = window.Link()
sys.stdout = sys.stderr
root = tk.Tk()
seen["tk"] = root.tk.call("info", "patchlevel")
def failed(*error):
    seen["errors"].append("".join(traceback.format_exception(*error))[-600:])
    save()
root.report_callback_exception = failed
project = str(Path(home) / "pendulum-demo")
app = window.App(root, link, choose=lambda: project)
app.raise_window = lambda: (seen.__setitem__("raised", seen["raised"] + 1), save())
real_notice = app.notice
def notice(message="", error=False):
    seen["notices"].append(message)
    save()
    real_notice(message, error)
app.notice = notice

def until(test, then, limit=800):
    if test():
        return then()
    if limit:
        root.after(25, until, test, then, limit - 1)
    else:
        seen["errors"].append("gave up before " + then.__name__)
        save()

def listed():
    seen["list_seconds"] = time.time() - started
    seen["rows"] = len(app.rows)
    save()
    do = os.environ.get("PM_TEST_DO", "")
    if do == "work":
        app.add_folder()
        until(lambda: getattr(app.dialog, "alias", None) and not app.task, add)

def add():
    app.dialog.alias.value.set("pendulum-demo")
    for box in app.dialog.apps.values():
        box.set(checked=True)
    next(b for b in app.dialog.foot.winfo_children() if getattr(b, "caption", "") == "Add").invoke()
    until(lambda: not app.task and app.rows and not app.listing, added)

def added():
    seen["added"] = app.rows[0]["mode"]
    app.show_page("live", True)
    until(lambda: app.live and app.live["folders"], live)

def live():
    seen["live"] = app.live["folders"][0]["name"]
    app.set_mode(app.rows[0], "off")
    until(lambda: not app.task and not app.listing and app.rows[0]["mode"] == "off", off)

def off():
    seen["off"] = True
    save()

until(lambda: app.page is not None, listed)
if os.environ.get("PM_TEST_DO") == "close":
    until(lambda: app.rows, lambda: (app.set_mode(app.rows[0], "off"), root.after(150, app.close)))

def command():
    if (Path(home) / "close").exists():
        return app.close()
    root.after(50, command)

command()
while not app.closed:
    hidden.settle(root, .05)
link.close()
'''

PICTURE = next((p / "design/picture" for p in (HERE.parent, HERE.parent.parent, HERE.parent.parent.parent)
                if (p / "design/picture/hidden.py").is_file()), None)
PICTURE = Path(os.environ.get("PM_TEST_PICTURE") or PICTURE or HERE)


@unittest.skipUnless(sys.platform == "darwin" and (HERE / "window.py").is_file()
                     and (PICTURE / "pointer.dylib").is_file(), "Needs the window and the hidden-window helper")
class RealWindow(unittest.TestCase):
    python = ""

    @classmethod
    def setUpClass(cls):
        try:
            for name in ("pointer.dylib", "picture.dylib"):
                ctypes.CDLL(str(PICTURE / name))
        except OSError as error:
            raise unittest.SkipTest(f"The hidden-window helper cannot be loaded: {error}")
        # PM_TEST_PYTHON runs the window with another Python, for example one with an older Tk.
        cls.python = os.environ.get("PM_TEST_PYTHON") or dashboard.window_python()[0]

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="pm-real-window-")
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        (self.home / "Desktop").mkdir()
        self.project = self.home / "pendulum-demo"
        self.project.mkdir()
        subprocess.run(["git", "init", "-q", "--template=", "."], cwd=self.project, check=True,
                       env=dict(PATH=os.environ["PATH"], HOME=str(self.home)))
        (self.home / "service.py").write_text(SERVICE)
        (self.home / "hidden_window.py").write_text(WINDOW)
        self.processes = []
        self.addCleanup(self.stop)

    def stop(self):
        (self.home / "close").touch()
        for process in self.processes:
            try:
                process.wait(20)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    def start(self, **extra):
        env = dict(os.environ, HOME=str(self.home), PM_TEST_PICTURE=str(PICTURE), PM_TEST_STARTED=str(time.time()),
                   PM_TEST_WINDOW_PYTHON=self.python, **extra)
        process = subprocess.Popen([sys.executable, "-I", "-B", str(self.home / "service.py"), str(HERE),
                                    str(self.home), str(self.home / "hidden_window.py")], env=env, cwd=self.home,
                                   stdout=subprocess.DEVNULL, stderr=(self.home / "errors").open("ab"))
        self.processes.append(process)
        return process

    def seen(self, field, name="one", seconds=40):
        path = self.home / f"window-{name}.json"
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if (self.home / "no-helper").exists():
                self.skipTest("The hidden-window helper cannot be loaded")
            if path.exists() and field in (data := json.loads(path.read_text())) and data[field]:
                self.assertEqual(data["errors"], [])
                return data
            time.sleep(.05)
        errors = self.home / "errors"
        self.fail(f"No {field}: {path.read_text() if path.exists() else ''} "
                  f"{errors.read_text()[-2000:] if errors.exists() else ''}")

    def gone(self, pid):
        for _ in range(100):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(.05)
        self.fail("The window stayed behind")

    def test_add_live_change_of_mode_second_start_and_close(self):
        first = self.start(PM_TEST_DO="work")
        data = self.seen("off")
        self.assertEqual((data["added"], data["live"]), ("summary", "pendulum-demo"))
        print(f"Tk {data['tk']}", file=sys.stderr)
        print(f"start until the first list was drawn: {data['list_seconds']:.2f} s", file=sys.stderr)
        second = self.start(PM_TEST_NAME="two")
        self.assertEqual(second.wait(10), 0)
        self.assertTrue(self.seen("raised")["raised"])
        self.assertFalse((self.home / "window-two.json").exists())
        (self.home / "close").touch()
        self.assertEqual(first.wait(10), 0)
        self.gone(data["pid"])

    def test_closing_during_an_action_finishes_it(self):
        self.start(PM_TEST_DO="work")
        data = self.seen("off")
        (self.home / "close").touch()
        self.processes[0].wait(10)
        (self.home / "close").unlink()
        (self.home / "changed").unlink()
        (self.project / "paused").unlink()
        second = self.start(PM_TEST_DO="close", PM_TEST_SLOW="3", PM_TEST_NAME="two")
        data = self.seen("rows", "two")
        self.gone(data["pid"])                          # the window closes at once
        self.assertIsNone(second.poll())                # the service still works
        self.assertFalse((self.home / "changed").exists())
        self.assertEqual(second.wait(10), 0)
        self.assertEqual((self.home / "changed").read_text(), "off")

    def test_the_window_sees_the_end_of_a_killed_service(self):
        process = self.start()
        data = self.seen("list_seconds")
        process.kill()
        process.wait()
        time.sleep(.5)
        os.kill(data["pid"], 0)             # it stays and says that Project Monitor stopped
        (self.home / "close").touch()
        self.gone(data["pid"])


if __name__ == "__main__":
    unittest.main()
