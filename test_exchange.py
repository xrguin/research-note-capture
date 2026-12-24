"""The exchange between computers: the parts, then fictional computers against the real website code on loopback.

The second half needs the lead's workspace (check/world.py, check/server.mjs, site3/) and node. It is skipped
without them. PM_LAB names that folder if it is not two levels above this file. Nothing leaves this computer.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import http.client
import json
import os
from pathlib import Path
import shutil
import sqlite3
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import exchange

LAB = Path(os.environ.get("PM_LAB") or HERE.parent.parent)
CANDIDATE = LAB / "site-all/worker-projects.js"      # the candidate of the website for this version
OLDER_SITE = LAB / "site/worker-projects.js"
ORIGIN_URL = "https://github.com/fiction/bridge.git"
NBSP, WIDE, JOINER = chr(0xa0), chr(0x3000), chr(0x200d)


class ScreenTest(unittest.TestCase):
    def test_unusual_spaces_and_joiners_become_plain(self):
        self.assertEqual(exchange.screen(f" Grid{NBSP}size{WIDE}A{JOINER}B\tdone\n"), "Grid size A B done")
        self.assertEqual(exchange.screen(""), "")

    def test_what_the_website_or_the_notes_refuse_stays(self):
        for text in ("see /Users/someone/x", "C:" + chr(92) + "data", "ecosystem: fine", "ask @lab.org",
                     "a@b.de", "password = hunter2", "gh" + "p_" + "a1" * 20, "<b>", "see www.example",
                     "api" + JOINER + "_key: 12", "x" + chr(7), chr(0xe000), "[private] x", None, 5):
            self.assertIsNone(exchange.screen(text), repr(text))

    def test_names_of_files_paths_hosts_and_options_stay(self):
        for text in ("Saved results/grid_error.png", "Fig. 2 is grid.pdf now", "Moved to ~/runs", "In /Volumes/disk/x",
                     "solver.f90 converges", "Fixed control.py", "Ran train --lr 0.1", "Used rm -rf on it",
                     "On node7.cluster.example", "At 10.0.0.12", chr(92) * 2 + "server" + chr(92) + "share",
                     "D:/runs/a/b", "It runs on 10.0.0.12.", "On lab-mac.local now", "Copied to anna@bench", "Redrew error.fig",
                     "Moved fig/v2/error_map", "Saved in results/grid_error", "Read RANS/LES/DNS.png", "solver.f95 converges", "See run.out"):
            self.assertEqual(exchange.named(text), "", text)
        for text in ("The error is 2.0 +/- 0.1 percent", "Set to 16 W/m/K at 3 m/s", "Compared SST/k-omega, e.g. on the U.S. data",
                     "The -x face is fixed", "Version 2.1.3 gives 1/2 of it", "Did 12 runs/day until 12/23/2026",
                     "T_out/T_in is 1.2 and recall@k is 0.9", "Compared RANS/LES/DNS and H2O/NaCl/KCl"):
            self.assertEqual(exchange.named(text), text)
        self.assertIsNone(exchange.named("password = hunter2"))

    def test_an_answer_that_drips_ends_in_time(self):
        server = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)

        def drip():
            connection, _ = server.accept()
            with connection:
                try:
                    connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 99\r\n\r\n")
                    for _ in range(60):
                        connection.sendall(b" ")
                        time.sleep(.1)
                except OSError:
                    pass
        threading.Thread(target=drip, daemon=True).start()
        port, plain = server.getsockname()[1], http.client.HTTPConnection

        def connection(host, timeout, context):
            return plain("127.0.0.1", port, timeout=timeout)
        with patch.object(http.client, "HTTPSConnection", connection), \
                patch.object(exchange.relay, "validate", lambda origin: origin):
            started = time.monotonic()
            with self.assertRaises(exchange.Unreachable):
                exchange.post("fictional", "token", {}, 1)
        self.assertLess(time.monotonic() - started, 4)

    def test_cut_to_the_limit_after_screening(self):
        self.assertEqual(len(exchange.screen("word " * 200)), 319)
        self.assertIsNone(exchange.screen("x" * 318 + " password: abc"))

    def test_received_text_is_plain_and_cut(self):
        self.assertEqual(exchange.plain("a\nb\x1b[0m" + "c" * 400)[:6], "a b [0")
        self.assertEqual(len(exchange.plain("c" * 400)), 320)
        self.assertEqual(exchange.plain(["x"]), "")
        self.assertEqual(exchange.plain("This  Mac "), "This Mac")


class Home(unittest.TestCase):
    """A temporary home folder with the copies of one project folder."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        home = Path(self.tmp.name).resolve()
        patcher = patch.dict(os.environ, HOME=str(home), USERPROFILE=str(home), XDG_CACHE_HOME=str(home / ".cache"),
                             LOCALAPPDATA=str(home / "Local"))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.root = home / "demo"
        self.now = int(time.time())
        self.day = exchange.figures.day_of(self.now)

    def status(self, origin="a" * 16, computer="Linux lab", at=None, **more):
        at = at or self.now - 30
        return dict({"from": origin, "computer": computer, "day": self.day, "at": at, "goal": None,
                     "chats": [{"app": "claude", "busy": True, "at": at, "spans": [[at - 100, at]]}],
                     "entries": [{"id": "0" * 16, "at": at, "app": "codex", "text": "T", "next": "", "decision": ""}]},
                    **more)

    def put(self, *statuses, **state):
        exchange.write_json(exchange.file_of(self.root), dict(state, statuses={str(n): s for n, s in enumerate(statuses)}))



class CopyTest(Home):
    """Copies are data of others."""

    def test_a_chat_of_another_computer_is_marked(self):
        self.put(self.status(), self.status("b" * 16, "This Mac"), self.status("c" * 16, "Linux lab"))
        with patch.object(exchange.live_feed, "this_computer", lambda: "This Mac"):
            found = exchange.others(self.root, self.day)
        self.assertEqual([s["computer"] for s in found], ["Linux lab", "Linux lab 2", "This Mac (other)"])
        chat = found[2]["chats"][0]
        self.assertEqual((chat["computer"], chat["other"], chat["doing"], chat["busy"]), ("This Mac (other)", True, "", True))

    def test_antigravity_is_the_third_app(self):
        status = self.status()
        status["chats"][0]["app"] = status["entries"][0]["app"] = "antigravity"
        self.put(status)
        found, = exchange.others(self.root, self.day)
        self.assertEqual((found["chats"][0]["app"], found["entries"][0]["app"]), ("antigravity", "antigravity"))

    def test_a_message_in_antigravity_counts_from_its_reply_on(self):
        # Before that nobody knows whether it is private.
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE turns(seq INTEGER PRIMARY KEY, client, chat, asked, question, answered)")
            at = ["2026-12-23T10:%02d:00+00:00" % minute for minute in range(6)]
            db.executemany("INSERT INTO turns VALUES (?,?,?,?,?,?)", [
                (1, "antigravity", "a", at[1], "", at[2]), (2, "antigravity", "a", at[3], "", ""),
                (3, "antigravity", "a", at[4], "", None), (4, "claude", "c", at[4], "", None),
                (5, "antigravity", "b", at[1], None, at[2])])
            self.assertEqual(exchange.turns_query(at[0])(db), (
                [[1, "antigravity", "a", at[1], at[2]], [4, "claude", "c", at[4], None]],
                {("antigravity", "a"), ("antigravity", "b")}))  # what they do now is not told either

    def test_an_old_status_counts_as_idle(self):
        self.put(self.status(at=self.now - 901))
        self.assertFalse(exchange.others(self.root, self.day)[0]["chats"][0]["busy"])

    def test_the_age_of_a_chat_is_that_of_its_last_work(self):
        # The website takes a status again after ten minutes, also one in which nothing changed.
        status = self.status(at=self.now - 30)
        status["chats"][0].update(at=self.now - 3 * 3600, busy=False, spans=[[self.now - 4 * 3600, self.now - 3 * 3600]])
        self.put(status)
        found = exchange.others(self.root, self.day)[0]
        self.assertEqual((found["at"], found["chats"][0]["at"]), (self.now - 30, self.now - 3 * 3600))
        # While it works, it gives the time of the question. Its last piece runs on until the status.
        status["chats"][0].update(at=self.now - 3000, busy=True, spans=[[self.now - 3000, self.now - 30]])
        self.put(status)
        chat, = exchange.others(self.root, self.day)[0]["chats"]
        self.assertEqual((chat["busy"], chat["at"]), (True, self.now - 30))

    def test_times_are_those_of_this_computer(self):
        self.put(self.status(at=self.now - 30), skew=7200)
        found = exchange.others(self.root, self.day)[0]
        self.assertEqual(found["at"] - (self.now - 30), min(7200, found["at"] - (self.now - 30)))
        self.assertEqual(found["chats"][0]["spans"][0][1] - found["chats"][0]["spans"][0][0], 100)

    def test_damaged_and_hostile_copies_give_nothing_or_plain_text(self):
        path = exchange.file_of(self.root)
        path.parent.mkdir(parents=True)
        for content in (b"", b"{", b"[1]", b"null", b"\xff\xfe", b'{"statuses":5}', b'{"statuses":{"a":1}}',
                        b'{"statuses":{"a":{"from":1}}}', b'{"skew":"x","statuses":[]}', b"[" * 100000):
            path.write_bytes(content)
            self.assertEqual(exchange.others(self.root), [], content[:40])
        self.put(self.status(computer="X\nY" + "z" * 99,
                             chats=[{"app": "claude", "busy": "yes", "at": self.now, "doing": "rm -rf",
                                     "spans": [[1, self.now]]}],
                             goal={"text": "g" * 999, "done": 1, "of": 2},
                             entries=[{"id": "i" * 99, "at": self.now, "app": "x", "text": "a\x00b" + "c" * 999,
                                       "next": None, "decision": ["d"], "question": "secret"}]))
        found, = exchange.others(self.root)
        self.assertNotIn("rm -rf", json.dumps(found))
        self.assertNotIn("secret", json.dumps(found))
        self.assertEqual((len(found["computer"]), len(found["goal"]["text"]), found["chats"][0]["busy"]), (40, 320, False))
        self.assertEqual((len(found["entries"][0]["text"]), found["entries"][0]["text"][:3]), (320, "a b"))
        self.assertGreaterEqual(found["chats"][0]["spans"][0][0], exchange.figures.midnight(self.day) - 86400)

    def test_a_note_from_before_the_folder_was_connected_stays(self):
        day = "2026-12-23"
        notes = [dict(slot=slot, rev=rev, day=day, at=1, app="claude", finding=slot, next="", decision="")
                 for slot, rev in (("old", 2), ("changed", 3), ("new", 1))]
        feed = SimpleNamespace(sources=SimpleNamespace(read=lambda *args: notes))
        folder = dict(root=self.root, workspace="w", baseline={"old": [2, ""], "changed": [2, ""]})
        self.assertEqual([e["text"] for e in exchange.own_entries(feed, folder, day, 0)], ["changed", "new"])

    def test_with_a_wrong_clock_a_corrected_note_keeps_its_day(self):
        noon = exchange.figures.midnight(self.day) + 43200
        note = dict(slot="n", rev=2, day=self.day, at=noon + 86400, made=noon, app="claude", finding="F", next="",
                    decision="")
        feed = SimpleNamespace(sources=SimpleNamespace(read=lambda *args: [note]))
        folder = dict(root=self.root, workspace="w", baseline={})
        for skew in (0, 600):
            self.assertEqual(len(exchange.own_entries(feed, folder, self.day, skew)), 1, skew)

    def ask_website(self, peek=lambda root: dict(mode="summary")):
        exchange.one_folder(None, dict(root=self.root), dict(origin="fictional"), "token", {}, "Desk", time.monotonic() + 9,
                            True, lambda: True, peek)

    def test_a_note_withdrawn_before_midnight_leaves_the_others(self):
        """It was all of that day, and the last check had just sent it."""
        yesterday, clock, sent = exchange.next_day(self.day, -1), [exchange.figures.midnight(self.day) - 300], []
        entries = {yesterday: [dict(text="Withdrawn soon")]}

        def post(origin, token, body, seconds):
            sent.append((body["day"], len(body["entries"])))
            return 200, dict(allowed=True, at=int(clock[0]), present=["b"], status=[]), clock[0]
        exchange.write_json(exchange.file_of(self.root), dict(allowed=True, since=1, present=["b"]))
        with patch.object(exchange, "post", post), patch.object(exchange.time, "time", lambda: clock[0]), \
                patch.object(exchange, "status_of", lambda feed, folder, day, *rest: dict(
                    day=day, chats=[], entries=entries.get(day, []))):
            self.ask_website()
            entries.clear()
            clock[0] += 600
            self.ask_website()
            self.ask_website()
        self.assertEqual(sent, [(yesterday, 1), (yesterday, 0), (self.day, 0), (self.day, 0)])

    def test_off_while_the_copies_are_written_leaves_none(self):
        looks = [dict(mode="summary"), dict(mode="off")]
        with patch.object(exchange, "status_of", lambda *args: dict(chats=[], entries=[])), \
                patch.object(exchange, "post", side_effect=exchange.Unreachable), self.assertRaises(exchange.Unreachable):
            self.ask_website(lambda root: looks.pop(0))
        self.assertEqual((looks, exchange.file_of(self.root).exists()), ([], False))

    def test_a_damaged_copy_does_not_stop_the_others(self):
        self.put(self.status(at=self.now - 31 * 86400), self.status("b" * 16))
        (exchange.copies() / "0.json").mkdir()
        exchange.write_json(exchange.copies() / "1.json", dict(statuses=5))
        rows = [dict(root=root, version=None) for root in (self.root, self.root.parent / "second")]
        os.replace(exchange.copies() / "1.json", exchange.file_of(rows[1]["root"]))
        with patch.object(exchange, "registry", lambda: dict(folders=rows)):
            exchange.run(peek=lambda root: None)
        self.assertEqual(len(json.loads(exchange.file_of(self.root).read_bytes())["statuses"]), 1)
        for present in (5, [["x"]], None):
            state = dict(present=present)
            self.assertTrue(exchange.keep(state, dict(present=["a" * 16], status=[]), self.now))

    def test_copies_older_than_30_days_are_gone(self):
        self.put(self.status(at=self.now - 31 * 86400), self.status("b" * 16, at=self.now - 29 * 86400))
        self.assertEqual(len(exchange.others(self.root)), 1)
        with patch.object(exchange, "registry", lambda: dict(folders=[dict(root=self.root, version=None)])):
            exchange.run(peek=lambda root: None)
        self.assertEqual(len(json.loads(exchange.file_of(self.root).read_bytes())["statuses"]), 1)

    def test_an_interrupted_write_keeps_the_old_file(self):
        self.put(self.status())
        with patch.object(exchange.os, "replace", side_effect=OSError("cut off")), self.assertRaises(OSError):
            self.put()
        self.assertEqual(len(exchange.others(self.root)), 1)
        self.assertEqual([p.name for p in exchange.copies().iterdir()], [exchange.file_of(self.root).name])

    def test_off_and_unconnected_folders_keep_nothing(self):
        self.put(self.status())
        with patch.object(exchange, "registry", lambda: dict(folders=[dict(root=self.root, version=1)])):
            exchange.run(peek=lambda root: {"mode": "off"})
        self.assertFalse(exchange.file_of(self.root).exists())
        self.put(self.status())
        with patch.object(exchange, "registry", lambda: None):
            exchange.run()
        self.assertFalse(exchange.file_of(self.root).exists())

    def test_an_unreadable_registry_deletes_nothing(self):
        self.put(self.status())
        with patch.object(exchange, "registry", side_effect=OSError("locked")):
            exchange.run()
        self.assertEqual(len(exchange.others(self.root)), 1)

    def test_the_name_of_this_computer(self):
        first = exchange.computer()
        self.assertFalse(first["asked"])
        self.assertTrue(0 < len(first["name"]) <= 40)
        for wrong in ("", " ", "x" * 41, "/home/me", None):
            with self.assertRaises(ValueError):
                exchange.set_computer_name(wrong)
        exchange.set_computer_name(f" Linux{NBSP}lab ")
        self.assertEqual(exchange.computer(), {"name": "Linux lab", "asked": True})
        (exchange.cache() / "computer.json").unlink()
        self.assertFalse(exchange.computer()["asked"])

    def test_the_part_of_the_check_has_a_time_limit(self):
        hold = threading.Event()
        self.addCleanup(hold.set)
        with patch.object(exchange, "run", lambda: hold.wait(30)), patch.object(exchange, "BUDGET", -4.5):
            start = time.monotonic()
            exchange.after_check()
        self.assertLess(time.monotonic() - start, 3)


class MinuteTest(unittest.TestCase):
    def test_while_the_window_is_open_it_asks_once_a_minute_unless_busy(self):
        done, ran, busy = threading.Event(), [], [True, False, True, False]

        def run(**options):
            ran.append(options["check"])
            done.set()
        with patch.object(exchange, "run", run), patch.object(exchange, "MINUTE", .01):
            exchange.every_minute(done, lambda: not busy.pop(0), first=0)
        self.assertEqual((ran, len(busy)), ([False], 2))


try:
    import dashboard
except ImportError:
    dashboard = None


@unittest.skipUnless(hasattr(dashboard, "exchange"), "the lines for the service are not applied")
class ServiceTest(Home):
    """The few lines in the service."""

    def session(self):
        class Actions:
            GuiError = ValueError

            def list_folders(self):
                return []

            def perform(self, action, root, **options):
                return "Done."
        return dashboard.Session(Actions())

    def test_the_name_travels_between_window_and_service(self):
        session = self.session()
        self.assertFalse(session.handle({"action": "list"})["computer"]["asked"])
        answer = session.handle({"action": "computer_name", "name": "Desk Mac", "confirmed": True})
        self.assertEqual(answer["message"], "Saved")
        self.assertEqual(session.handle({"action": "list"})["computer"], {"name": "Desk Mac", "asked": True})
        for wrong in ({"name": "a/home/x", "confirmed": True}, {"name": "A", "confirmed": False},
                      {"name": "A", "confirmed": True, "key": "x"}):
            with self.assertRaises(dashboard.Problem):
                session.handle(dict(wrong, action="computer_name"))

    def test_off_and_removal_delete_the_copies_at_once(self):
        session = self.session()
        for mode, kept in (("summary", True), ("off", False)):
            self.put(self.status())
            session.rows = {"k": self.root}
            session.handle({"action": "mode", "key": "k", "mode": mode, "confirmed": True})
            session.finish()
            self.assertEqual(exchange.file_of(self.root).exists(), kept, mode)

    def test_uninstall_leaves_nothing_in_the_cache_folder(self):
        self.put(self.status())
        exchange.set_computer_name("Desk Mac")
        folder = exchange.cache()
        dashboard.forget_cache(folder)
        self.assertFalse(folder.exists())


# ------------------------------------------------------------ fictional computers and the real website code

def computer(home, port, client):
    """One fictional computer: reads Python from stdin, one JSON string per line, and answers with `result`."""
    # Only the files of the client that is put into this home count, not those next to this test.
    sys.path[:] = [entry for entry in sys.path if Path(entry).resolve() != HERE]
    for key, module in list(sys.modules.items()):
        if key != "__main__" and HERE in Path(getattr(module, "__file__", None) or "/").parents:
            del sys.modules[key]
    sys.path.insert(0, str(LAB / "check"))
    from world import ORIGIN, World
    w = World(home, port)
    os.environ.update(XDG_CACHE_HOME=str(w.home / ".cache"), LOCALAPPDATA=str(w.home / "Local"))
    w.version = Path(client)
    out, sys.stdout = sys.stdout, sys.stderr
    names = dict(w=w, ORIGIN=ORIGIN, Path=Path, json=json, os=os, time=time, subprocess=subprocess,
                 threading=threading, shutil=shutil, patch=patch)
    for line in sys.stdin:
        try:
            names["result"] = None
            exec(json.loads(line), names)
            answer = {"ok": names["result"]}
        except BaseException as error:
            import traceback
            answer = {"error": "".join(traceback.format_exception(error))[-1500:]}
        print(json.dumps(answer, default=str), file=out, flush=True)


class Computer:
    def __init__(self, home, port, client):
        self.home = Path(home)
        self.home.mkdir(parents=True)
        self.process = subprocess.Popen(
            [sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--computer", str(home), str(port), str(client)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)

    def __call__(self, code, **values):
        code = "".join(f"{key} = {value!r}\n" for key, value in values.items()) + code
        self.process.stdin.write(json.dumps(code) + "\n")
        self.process.stdin.flush()
        line = self.process.stdout.readline()
        answer = json.loads(line) if line else {"error": "the computer stopped"}
        if "error" in answer:
            raise AssertionError(answer["error"])
        return answer["ok"]

    def close(self):
        self.process.stdin.close()
        self.process.wait(20)
        self.process.stdout.close()


SETUP = """
w.folder()
subprocess.run(["git", "config", "remote.origin.url", url], cwd=w.root, check=True)
w.use(w.version)
w.load()
import exchange
exchange.set_computer_name(name)
w.add()
w.do("connect", origin=ORIGIN, pairing=w.pairing, cancel=threading.Event(), match=True)
w.do("mode", mode="summary")
assert w.check() is True

def check():
    ran = w.check()
    if not hasattr(w.timer, "exchange_statuses"):     # without the line in the timer
        exchange.run()
    return ran

def others(day=None):
    return exchange.others(w.root, day or exchange.figures.day_of(time.time()))

def seen():
    return sorted({s["computer"] for s in others()})

def route():
    with w.sender.registry() as db:
        workspace, = db.execute("SELECT origin FROM projects WHERE root=?", (str(w.root),)).fetchone()
        sender = w.sender.sender_id(db)
    return w.site.sql("SELECT * FROM routes WHERE workspace=?", workspace)[0]

def allow(on=1):
    r = route()
    hint, = w.site.sql("SELECT revision FROM repository_hints WHERE workspace=?", r["workspace"])
    status, answer = w.site.call("/settings/share-notes", dict(project=r["project"], workspace=r["workspace"],
                                 version=r["version"], match=hint["revision"], allow=on))
    assert status == 200, (status, answer)

def sent():
    return [data for path, data in w.site.log if path == "/v1/exchange"]
"""


@unittest.skipUnless(CANDIDATE.is_file() and (LAB / "check/world.py").is_file() and shutil.which("node"),
                     "needs the lead's check folder, the website candidate and node")
class NetworkTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(LAB / "check"))
        from together import site_copy
        cls.tmp = tempfile.TemporaryDirectory(prefix="exchange-")
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.dir = Path(cls.tmp.name).resolve()
        site_copy(cls.dir / "site", CANDIDATE)
        site_copy(cls.dir / "older", OLDER_SITE)

    def server(self, site="site"):
        process = subprocess.Popen(["node", "--no-warnings", "server.mjs"], cwd=self.dir / site, stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, text=True)
        self.addCleanup(process.wait, 10)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.stdin.close)
        return int(process.stdout.readline())

    def computers(self, port, *names, url=ORIGIN_URL, client=HERE):
        folder = Path(tempfile.mkdtemp(dir=self.dir))
        made = []
        for name in names:
            one = Computer(folder / name.replace(" ", "-"), port, client)
            self.addCleanup(one.close)
            made.append(one)
        with ThreadPoolExecutor(3) as pool:     # they are set up side by side
            list(pool.map(lambda one, name: one(SETUP, url=url, name=name), made, names))
        return made

    def everybody_allowed(self, *all_):
        for one in all_:
            one("allow()")
        for _ in range(2):
            for one in all_:
                one("check()")

    def test_every_pair_sees_what_it_may(self):
        port = self.server()
        a, b, c = self.computers(port, "Desk Mac", "Linux lab", "Windows desk")
        d, = self.computers(port, "Elsewhere", url="https://github.com/fiction/other.git")
        for n, one in enumerate((a, b, c, d)):
            one("""
w.turn("claude", 1, "Fictional question", "Fictional answer")
w.note("Title", finding="Finding of " + who)
(w.root / "research").mkdir()
(w.root / "research/goal.json").write_text(json.dumps({"goal": "Goal of " + who, "status": "active"}))
check()
""", who=f"computer {n}")
        # Nothing is allowed yet: only empty questions went out, and nothing came back.
        for one in (a, b, c, d):
            self.assertEqual(one("result = others()"), [])
            for body in one("result = sent()"):
                self.assertEqual((body["chats"], body["goal"], body["entries"]), ([], None, []))
        self.everybody_allowed(a, b, c, d)
        self.assertEqual(a("result = seen()"), ["Linux lab", "Windows desk"])
        self.assertEqual(b("result = seen()"), ["Desk Mac", "Windows desk"])
        self.assertEqual(c("result = seen()"), ["Desk Mac", "Linux lab"])
        self.assertEqual(d("result = seen()"), [])
        other = a("result = others()")[0]
        self.assertEqual([e["text"] for e in other["entries"]], ["Finding of computer 1"])
        self.assertEqual(other["goal"], {"text": "Goal of computer 1", "done": 0, "of": 0})
        self.assertEqual([(x["app"], x["computer"], x["doing"]) for x in other["chats"]], [("claude", "Linux lab", "")])
        self.assertTrue(other["chats"][0]["spans"])
        self.assertEqual(a("result = exchange.days(w.root)"), [other["day"]])
        # The Live Monitor and the Research page show them, apart from the chats of this computer.
        self.assertEqual(a("""
import live_feed, research_day
feed, data = live_feed.Feed(), None
while not (data and data["folders"]):
    data = feed.live(str)
    time.sleep(.05)
result = sorted([c["computer"], c.get("other", False), c["doing"] == ""] for c in data["folders"][0]["chats"])
"""), [["Linux lab", True, True], [a("import live_feed; result = live_feed.this_computer()"), False, False],
       ["Windows desk", True, True]])
        page = a('result = research_day.Research().data("", str)')
        project, = page["projects"]
        self.assertEqual({e["computer"] for e in project["entries"]} - {"Linux lab", "Windows desk"},
                         {a("result = live_feed.this_computer()")})
        self.assertEqual(sorted(e["text"] for e in project["entries"]),
                         ["Finding of computer 0", "Finding of computer 1", "Finding of computer 2"])
        self.assertEqual((project["chats"], len(project["computers"])), (3, 3))
        # The five-minute check runs the exchange after the sending, also when the sending failed.
        self.assertEqual(a("""
import project_timer, sys
def failing(*args, **options):
    raise OSError("offline")
result = []
for tick in (lambda *args, **options: None, failing):
    with patch.object(project_timer, "tick", tick), patch.object(exchange, "after_check") as after, \
            patch.object(sys, "argv", ["timer", "--tick", *w.scope()]):
        try:
            project_timer.main()
        except SystemExit:
            pass
    result.append(after.call_count)
"""), [1, 1])

    def test_nothing_that_must_not_travel_is_sent(self):
        port = self.server()
        a, b = self.computers(port, "Desk Mac", "Linux lab")
        self.everybody_allowed(a, b)
        a("""
w.do("mode", mode="chat")
w.check(); w.check()
w.turn("claude", 1, "Zqquestion", "Zqreply")
w.turn("codex", 2, "[private] Zqprivate", "Zqprivatereply")
(w.root / "Zqfolder").mkdir()
(w.root / "Zqfolder/Zqfigure.png").write_bytes(b"Zqpicture")
(w.root / "research").mkdir()
(w.root / "research/goal.json").write_text(json.dumps({"goal": "Compare grids", "criteria": ["Zqcriterion"], "notes": "Zqgoalnote"}))
health = w.root / ".research/health/x"; health.mkdir(parents=True)
(health / "1.json").write_text(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "step": 1,
    "steps": ["Zqstepname"], "command": "Zqcommand"}))
import io, sqlite3
lab = Path.home() / ".research-lab/v5"; lab.mkdir(parents=True)
db = sqlite3.connect(lab / "live.sqlite3")
db.execute("CREATE TABLE live_sessions(session_id, path_key, client, doing, busy, updated_at)")
db.execute("CREATE TABLE live_activity(path_key, goal, goal_progress, updated_at)")
db.execute("INSERT INTO live_sessions VALUES (?,?,?,?,?,?)",
    ("fictional-claude-1", os.path.normcase(str(w.root)), "claude", "ran Zqdoing Zqfigure.png", 1, time.time()))
db.execute("INSERT INTO live_activity VALUES (?,?,?,?)", (os.path.normcase(str(w.root)), "Compare grids", "1/3 Zqprogress", time.time()))
db.commit(); db.close()
with w.sender.workspace(w.root / w.sender.STATE, lock_timeout=3) as (pub, host):
    fields = dict(question="Zqnotequestion", idea="Zqidea", evidence="Zqevidence", method="Zqmethod", limits="Zqlimits",
                  next="Next step", finding="None", title="Zqtitle")
    w.note_code.capture(pub, host, "result", None, io.BytesIO(json.dumps(fields).encode()), w.note_code._now())
check()
with w.sender.workspace(w.root / w.sender.STATE, lock_timeout=3) as (pub, host):
    fields.update(finding="Saved Zqfolder/Zqfigure.png", next="Run python Zqtrain.py --fast", title="Second")
    w.note_code.capture(pub, host, "result", None, io.BytesIO(json.dumps(fields).encode()), w.note_code._now())
db = sqlite3.connect(lab / "live.sqlite3")
db.execute("UPDATE live_activity SET goal='Fix ~/Zqfolder and Zqsolver.f90'")
db.commit(); db.close()
check()
""")
        bodies = a("result = sent()")
        self.assertTrue(any(body["chats"] and body["goal"] and body["entries"] for body in bodies), "nothing was sent")
        everything = json.dumps([bodies, b("check(); result = others()"),
                                 b("result = sent()")]).casefold()
        self.assertNotIn("zq", everything)
        self.assertNotIn(str(a.home).casefold(), everything)
        for body in bodies:
            self.assertEqual(set(body), {"project", "workspace", "version", "computer", "day", "chats", "goal",
                                         "entries", "since"})
        # The private message is no time of work either: one chat of Claude, none of Codex.
        chats = b("result = others()")[0]["chats"]
        self.assertEqual([c["app"] for c in chats], ["claude"])

    def test_a_private_message_that_research_lab_sees_leaves_no_time(self):
        port = self.server()
        a, b = self.computers(port, "Desk Mac", "Linux lab")
        self.everybody_allowed(a, b)
        chat = a("""
import sqlite3
w.turn("claude", 1, "Question", "Answer")
time.sleep(1.1)
start = int(time.time())
w.prompt("claude", 2, "[private] Question")
time.sleep(1.1)
lab = Path.home() / ".research-lab/v5"; lab.mkdir(parents=True)
db = sqlite3.connect(lab / "live.sqlite3")
db.execute("CREATE TABLE live_sessions(session_id, path_key, client, doing, busy, updated_at)")
db.execute("CREATE TABLE live_activity(path_key, goal, goal_progress, updated_at)")
db.execute("INSERT INTO live_sessions VALUES (?,?,?,?,?,?)",
    ("fictional-claude-1", os.path.normcase(str(w.root)), "claude", "thinking", 1, time.time()))
db.commit(); db.close()
check()
chat, = sent()[-1]["chats"]
result = [chat["busy"], chat["at"] <= start]
""")
        self.assertEqual(chat, [False, True])

    def test_an_answer_on_its_way_does_not_bring_the_copies_back(self):
        port = self.server()
        a, b = self.computers(port, "Desk Mac", "Linux lab")
        self.everybody_allowed(a, b)
        b('w.note("N", finding="From the other"); check()')
        self.assertEqual(a("""
real = exchange.post
def late(*args):
    answered = real(*args)
    w.do("mode", mode="off")
    exchange.drop(w.root)
    return answered
with patch.object(exchange, "post", late):
    exchange.run()
result = [p.name for p in exchange.copies().iterdir() if b"From the other" in p.read_bytes()]
"""), [])

    def test_the_window_asks_only_where_another_computer_takes_part(self):
        port = self.server()
        a, b = self.computers(port, "Desk Mac", "Linux lab")
        a("allow(); check(); check()")
        asked = "before = len(sent()); exchange.run(check=False); result = len(sent()) - before"
        self.assertEqual(a(asked), 0)
        b("allow(); check()")
        a("check()")
        self.assertEqual(a(asked), 1)

    def test_one_refused_text_does_not_stop_the_status(self):
        port = self.server()
        a, b = self.computers(port, "Desk Mac", "Linux lab")
        self.everybody_allowed(a, b)
        a("""
w.note("One", finding="Good finding")
w.note("Two", finding="The ecosystem: is stable")
w.note("Three", finding="Ask @lab.org about it")
w.note("Four", finding="Spaced out")
(w.root / "research").mkdir()
(w.root / "research/goal.json").write_text(json.dumps({"goal": "Read /Users/x first" + chr(0x3000)}))
check()
""")
        b("check()")
        other, = b("result = others()")
        self.assertEqual([e["text"] for e in other["entries"]], ["Good finding", "Spaced out"])
        self.assertIsNone(other["goal"])

    def test_whatever_passes_the_screen_is_accepted(self):
        port = self.server()
        a, b = self.computers(port, "Desk Mac", "Linux lab")
        self.everybody_allowed(a, b)
        pieces = ["a", " ", "@", ".", "lab", "org", ":", "user", "system", "/home/", "c", chr(92), "<", "`", "~~~",
                  "![", "](", "www", "//", "password", "api_key", "=", "bearer", "-----BEGIN", "sk-", "12345678",
                  "here", chr(0xa0), JOINER, chr(0x2028), chr(0xfeff), chr(0x7), chr(0xe000), chr(0x1f600),
                  chr(0x301), chr(0x378), chr(0xd800), "ß", "Σ", chr(0x212a), chr(0x17f), "FAKE_SECRET", "é"]
        import random
        chooser = random.Random(7)
        texts = ["".join(chooser.choice(pieces) for _ in range(chooser.randint(1, 6))) for _ in range(600)]
        texts += ["@abc.de", "x@here", "@hereé", "A:" + chr(92), "Superuser :", "x" * 320, chr(0x1f600) * 320]
        passed = [t for t in (exchange.screen(t) for t in texts) if t]
        self.assertGreater(len(passed), 100)
        refused = a("""
body = sent()[-1]
with w.sender.registry() as db:
    origin, fingerprint = w.gui.pin_for(db); account = w.sender.sender_id(db)
token = w.relay.keyring(origin, account, fingerprint)
result = []
for start in range(0, len(passed), 40):
    body["entries"] = [dict(id="%016x" % n, at=int(time.time()), app="", text=t, next="", decision="")
                       for n, t in enumerate(passed[start:start + 40])]
    body["version"] = route()["version"]
    status, answer, _ = exchange.post(origin, token, body, 20)
    if status != 200:
        result.append([start, status])
""", passed=passed)
        self.assertEqual(refused, [])

    def test_each_way_out_removes_the_copies(self):
        port = self.server()
        a, b, c = self.computers(port, "Desk Mac", "Linux lab", "Windows desk")
        for one, who in ((a, "A"), (b, "B"), (c, "C")):
            one('w.note("N", finding="Finding of " + who); check()', who=who)
        self.everybody_allowed(a, b, c)

        def gone(how, undo):
            with self.subTest(how):
                a("check()")
                self.assertEqual(a("result = seen()"), ["Windows desk"])
                c("check()")
                self.assertEqual(c("result = seen()"), ["Desk Mac"])
                b("check()")
                self.assertEqual(b("result = seen()"), [])
                self.assertEqual(b("result = exchange.others(w.root)"), [], "the own copies")
                before = len(b("result = sent()"))
                b("check()")
                asked = b("result = sent()")[before:]
                self.assertLessEqual(len(asked), 1)
                self.assertFalse([body for body in asked if body["entries"] or body["chats"]])
                b(undo)
                for one in (b, a, c, b, a, c):
                    one("check()")
                self.assertEqual(a("result = seen()"), ["Linux lab", "Windows desk"])
                self.assertEqual(b("result = seen()"), ["Desk Mac", "Windows desk"])

        b('w.do("mode", mode="off"); check()')
        self.assertEqual(b("result = len(sent())"), b("check(); result = len(sent())"), "Off asks nothing")
        gone("off", 'w.do("mode", mode="summary")')
        b("""
r = route()
def settings(**change):
    r = route()
    data = dict(project=r["project"], workspace=r["workspace"], version=r["version"], enabled=r["enabled"],
                detail=r["detail"], minutes=r["minutes"], archive=r["archive"], automatic=int(bool(r["auto_since"])),
                review_minutes=0, slack_minutes=0)
    data.update(change)
    status, answer = w.site.call("/settings/save", data)
    assert status == 200, (status, answer)
settings(enabled=0)
""")
        gone("paused on the website", "settings(enabled=1)")
        b("allow(0)")
        gone("no longer allowed", "allow()")
        b("""
r = route()
row, = w.site.sql("SELECT group_version FROM routes WHERE workspace=?", r["workspace"])
status, answer = w.site.call("/settings/project-trash", dict(action="delete", confirm="DELETE", routes=[dict(
    project=r["project"], workspace=r["workspace"], version=r["version"], group_version=row["group_version"])]))
assert status == 200, (status, answer)
""")
        gone("Project Trash", """
listed = w.site.call("/settings/list", {})[1]["trashed_projects"]
status, answer = w.site.call("/settings/project-trash", dict(action="restore", confirm="RESTORE", id=listed[0]["id"]))
assert status == 200, (status, answer)
check()
settings(enabled=1)
check()
allow()
""")
        b("""
with w.sender.registry() as db:
    me = w.sender.sender_id(db)
w.site.sql("UPDATE devices SET revoked=1 WHERE sender=?", me)
""")
        gone("computer revoked", 'w.site.sql("UPDATE devices SET revoked=0 WHERE sender=?", me)')

    def test_an_older_client_and_an_older_website(self):
        port = self.server()
        a, b = self.computers(port, "Desk Mac", "Linux lab")
        self.everybody_allowed(a, b)
        old = LAB / "client"
        folder = self.dir / "old-home"
        folder.mkdir()
        e = Computer(folder / "e", port, old)
        self.addCleanup(e.close)
        e("""
w.folder()
subprocess.run(["git", "config", "remote.origin.url", url], cwd=w.root, check=True)
w.use(w.version)
w.load()
w.add(clients="claude")
w.do("connect", origin=ORIGIN, pairing=w.pairing, cancel=threading.Event(), match=True)
assert w.check() is True
w.note("From version 23")
assert w.check() is True
""", url=ORIGIN_URL)
        a("check()")
        self.assertEqual(a("result = seen()"), ["Linux lab"])

        older = self.server("older")
        x, = self.computers(older, "Old site")
        x('check(); w.site.log.clear()')
        x("for _ in range(3): check()")
        self.assertEqual(x("result = len(sent())"), 0, "asked again within a day")
        x("""
path = exchange.copies() / "computer-state.json"
state = json.loads(path.read_bytes())
state["older"] -= 86401
exchange.write_json(path, state)
check(); check()
""")
        self.assertEqual(x("result = len(sent())"), 1)
        self.assertEqual(x("result = exchange.others(w.root)"), [])
        x("assert w.check() is True")
        # A computer that had copies and meets an older website shows nothing of others.
        a(f'w.site.port = {older}; check()')
        self.assertEqual(a("result = exchange.others(w.root)"), [])

    def test_a_computer_that_was_offline_for_a_day(self):
        port = self.server()
        a, b = self.computers(port, "Desk Mac", "Linux lab")
        self.everybody_allowed(a, b)
        b("""
import io, sqlite3
from datetime import datetime, timedelta
w.site.offline = True
exchange.run()
w.turn("claude", 1, "Yesterday", "Yesterday")
db = sqlite3.connect(w.root / w.hooks.DB)
db.execute("UPDATE turns SET asked=strftime('%Y-%m-%dT%H:%M:%f+00:00',asked,'-1 day'), "
           "answered=strftime('%Y-%m-%dT%H:%M:%f+00:00',answered,'-1 day')")
db.commit(); db.close()
with w.sender.workspace(w.root / w.sender.STATE, lock_timeout=3) as (pub, host):
    fields = dict(question="Q", idea="None", evidence="None", method="None", limits="None", next="None",
                  title="T", finding="Found yesterday")
    ref = w.note_code.capture(pub, host, "result", None, io.BytesIO(json.dumps(fields).encode()),
                        (datetime.fromisoformat(w.note_code._now()) - timedelta(days=1)).isoformat())
w.note("Today", finding="Found today")
w.site.offline = False
check()
""")
        a("check()")
        yesterday = a("result = exchange.next_day(exchange.figures.day_of(time.time()), -1)")
        found = a("result = exchange.others(w.root)")
        self.assertEqual({s["day"] == yesterday: [e["text"] for e in s["entries"]] for s in found},
                         {True: ["Found yesterday"], False: ["Found today"]})
        self.assertEqual(len([s for s in found if s["day"] == yesterday][0]["chats"]), 1)
        # What changes after the day ended reaches the others too.
        b("""
slot = ref.split()[0].rpartition("/")[0]
with w.sender.workspace(w.root / w.sender.STATE, lock_timeout=3) as (pub, host):
    w.note_code.capture(pub, host, "correction", slot + "/r1", io.BytesIO(json.dumps(dict(finding="Corrected")).encode()),
                        w.note_code._now())
check()
""")
        a("check()")
        texts = "result = [e['text'] for s in exchange.others(w.root, yesterday) for e in s['entries']]"
        self.assertEqual(a(texts, yesterday=yesterday), ["Corrected"])
        b("""
with w.sender.workspace(w.root / w.sender.STATE, lock_timeout=3) as (pub, host):
    day, entry = slot.split("/")
    host.edit(pub.author, (pub.author, pub.project, day, entry), 2, w.note_code._now(), withdraw=True)
    pub.exclude(day, entry)
check()
""")
        a("check()")
        self.assertEqual(a(texts, yesterday=yesterday), [])
        b("before = len(sent()); check()")
        self.assertEqual(b("result = [x['day'] == exchange.figures.day_of(time.time()) for x in sent()[before:]]"), [True],
                         "a day that did not change is not sent again")
        # Offline, the copies stay.
        a("w.site.offline = True; exchange.run()")
        self.assertEqual(len(a("result = exchange.others(w.root)")), 2)

    def test_a_clock_that_is_wrong(self):
        port = self.server()
        for offset in (240, 3 * 3600, -3 * 3600, 420, 86400, -86400):
            with self.subTest(offset=offset):
                a, b = self.computers(port, f"Wrong {offset}", f"Right {offset}",
                                      url=f"https://github.com/fiction/clock{offset + 20000}.git")
                self.everybody_allowed(a, b)
                a("""
import sqlite3
w.turn("claude", 1, "Question", "Answer")
db = sqlite3.connect(w.root / w.hooks.DB)
for column in ("asked", "answered"):
    db.execute(f"UPDATE turns SET {column}=strftime('%Y-%m-%dT%H:%M:%f+00:00',{column},?)", (f"{offset:+d} seconds",))
db.commit(); db.close()
real = time.time
time.time = lambda: real() + offset
check()
""", offset=offset)
                b("check()")
                chat = b("result = others()")[0]["chats"][0]
                self.assertLess(abs(chat["at"] - time.time()), 130 if abs(offset) > 300 else 310)
                self.assertTrue(all(abs(t - time.time()) < 310 for span in chat["spans"] for t in span), chat)
                b('w.turn("codex", 1, "Back", "Back"); check()')
                a("check()")
                found, day = a("result = others()"), exchange.figures.day_of
                if day(time.time() + offset) != day(time.time()):   # also three hours before midnight and after it
                    self.assertEqual(found, [])     # its calendar shows another day, on which nobody worked yet
                    continue
                chat = found[0]["chats"][0]
                # In the time of the wrong clock, so that ages are right there.
                expected = time.time() + (offset if abs(offset) > 120 else 0)
                self.assertLess(abs(chat["at"] - expected), 130, chat)

    def test_later_folders_and_pages(self):
        port = self.server()
        a, b, c = self.computers(port, "Desk Mac", "Linux lab", "Windows desk")
        a("allow(); check()")
        b("allow(); check()")
        a("check()")        # A knows B from here on
        older = """
day = exchange.figures.day_of(time.time() - 3 * 86400)
w.site.sql("INSERT INTO pm_exchange_status(workspace,day,at,body) VALUES (?,?,?,?)", route()["workspace"], day,
           int(time.time()) - 3 * 86400, json.dumps(dict(computer=name, chats=[], goal=None,
           entries=[dict(id="1" * 16, at=int(time.time()) - 3 * 86400, app="", text=name, next="", decision="")])))
"""
        received = 'result = sorted(e["text"] for s in exchange.others(w.root) for e in s["entries"])'
        b(older, name="Linux lab")
        a("check()")
        self.assertEqual(a(received), [], "written before the last answer")
        # A computer that newly takes part may have older days: everything is asked from the start.
        c("allow()")
        c(older, name="Windows desk")
        c("check()")
        a("check()")
        self.assertEqual(a(received), ["Linux lab", "Windows desk"])

    def test_a_website_that_does_not_answer(self):
        port = self.server()
        a, = self.computers(port, "Desk Mac")
        a("""
import socket
silent = socket.socket(); silent.bind(("127.0.0.1", 0)); silent.listen()
w.site.port = silent.getsockname()[1]
start = time.monotonic()
exchange.run(budget=2)
result = time.monotonic() - start
silent.close()
assert result < 4, result
""")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--computer"]:
        computer(*sys.argv[2:5])
    else:
        unittest.main()
