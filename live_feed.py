"""The data of the Live Monitor. Reads only: no folder lock, no write, no new database.

Times and chats come from the stores of the folders, sendings from the sender registry, and "doing" from the live
store of Research Lab if this computer has one. A source that does not answer keeps what it said last. Notes, goal
and figures are slow to read and are refreshed on a thread of their own.
"""
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import threading
import time

import codex_note
import conversation_hooks as hooks
import figures
import github_sender as sender
import gui_actions as gui
import relay_sender as relay
from labpilot import notes

SLOW_SECONDS = 30
ANSWER_SECONDS = .2     # `live` answers with what it has after this time
JOIN_SECONDS = 120      # spans with less between them are one span
WORKING_SECONDS = 3600  # a message without a reply counts as working this long, without Research Lab
BUSY_SECONDS = 900      # the same limit that Research Lab uses for a chat that was stopped from outside
LATE_SECONDS = 600
APPS = {"claude": "Claude Code", "codex": "Codex", "antigravity": "Antigravity"}
NOTICES = {"paused": "Paused on the website", "lowered": "Chats stopped on the website",
           "unknown": "Not known to the website yet"}


def this_computer():
    return {"darwin": "This Mac", "win32": "This Windows PC"}.get(sys.platform, "This Linux computer")


def peek(root):
    import folder_mode
    return folder_mode.peek(root)


class Sources:
    """SQLite files, opened read only and read again only after they changed."""

    def __init__(self):
        self.kept = {}

    def read(self, path, name, query):
        """query(db) of this file. The last answer if the file does not answer, None if there is none."""
        key = (str(path), name)
        last = self.kept.get(key)
        try:
            info = os.lstat(path)
            if not (stat.S_ISREG(info.st_mode) and figures.present(info)):
                return last[1] if last else None
            signature = (info.st_ino, info.st_mtime_ns, info.st_size)
            try:
                log = os.lstat(str(path) + "-wal")
                signature += (log.st_mtime_ns, log.st_size)
            except FileNotFoundError:
                pass
        except FileNotFoundError:
            self.kept.pop(key, None)
            return None
        except OSError:
            return last[1] if last else None
        if last and last[0] == signature:
            return last[1]
        try:
            # No wait: the next question comes in two seconds.
            with closing(sqlite3.connect(Path(path).as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
                value = query(db)
        except (sqlite3.Error, OSError, ValueError, KeyError, TypeError):
            return last[1] if last else None
        self.kept[key] = (signature, value)
        return value


class Controls:
    """What conversation_hooks asks a publisher for."""

    def __init__(self, values):
        self.control = values.get


def has(db, table):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def registry_query(db):
    """Per folder: alias, website ID, whether it is connected and the last pass without an error."""
    found = {}
    if not has(db, "projects"):
        return found
    exclusive = gui.exclusive_registry(db)
    paired = gui.pin_for(db)
    account = sender.sender_id(db) if paired else None
    for row in db.execute("SELECT " + gui.FIELDS + " FROM projects"):
        last = None
        if has(db, "relay_schedule"):
            last = db.execute("SELECT last_pass FROM relay_schedule WHERE workspace=?", (row[3],)).fetchone()
        found[row[1]] = dict(alias=row[0], workspace=row[3], exclusive=exclusive, sent=(last[0] or None) if last else None,
                             connected=bool(paired and relay.joined(db, row, paired[0], account)))
    return found


def index_query(db):
    return dict(db.execute("SELECT root,alias FROM selected")) if has(db, "selected") else {}


def turns_query(since):
    def query(db):
        controls = dict(db.execute("SELECT key,value FROM controls"))
        # No text and closed at once: a request that a program made by itself. Alone it is no chat. Where a person
        # wrote too, it is work of that chat, for example when a background task has reported to Claude.
        rows = db.execute("SELECT seq,client,chat,asked,answered FROM turns WHERE (asked>=? OR answered>=?) "
                          "AND chat IN (SELECT chat FROM turns WHERE NOT "
                          "(question IS NULL AND answered IS NOT NULL AND answered='')) ORDER BY seq",
                          (since, since)).fetchall()
        silent = [client for client in hooks.CONFIG if client in controls and not db.execute(
            "SELECT 1 FROM turns WHERE client=? AND seq>? AND (question IS NOT NULL OR client='antigravity') AND answered>'' LIMIT 1",
            (client, int(controls.get("setup-start/" + client) or 0))).fetchone()]
        return controls, rows, silent
    return query


def aside_query(stamps):
    return lambda db: sum(len(relay.chats_set_aside(db, stamp)) for stamp in stamps)


def controls_query(db):
    return dict(db.execute("SELECT key,value FROM controls"))


def sessions_query(db):
    """What Research Lab knows: the chats and the last activity, by folder."""
    sessions, activity = {}, {}
    if has(db, "live_sessions"):
        for session, path, client, doing, busy, at in db.execute(
                "SELECT session_id,path_key,client,doing,busy,updated_at FROM live_sessions"):
            sessions.setdefault(path, []).append((session, client, doing, bool(busy), float(at)))
    if has(db, "live_activity"):
        for path, goal, progress, at in db.execute(
                "SELECT path_key,goal,goal_progress,updated_at FROM live_activity"):
            activity[path] = (str(goal), str(progress), float(at))
    return sessions, activity


def epoch(raw):
    return datetime.fromisoformat(raw).timestamp() if raw else None


def joined(spans):
    out = []
    for begin, end in sorted(spans):
        if out and begin - out[-1][1] < JOIN_SECONDS:
            out[-1][1] = max(out[-1][1], end)
        else:
            out.append([begin, end])
    return out


def chats(rows, state, sessions, now, start):
    """One entry per chat of today, with its spans from question to answer."""
    lab = {}
    for session, client, doing, busy, at in sessions:
        try:
            lab[client, codex_note.session_label(state, client, session)] = (doing, busy, at)
        except codex_note.CaptureConflict:
            pass
    by_chat = {}
    for seq, client, chat, asked, answered in rows:
        by_chat.setdefault((client, chat), []).append((epoch(asked), epoch(answered), answered is None))
    found = []
    for (client, chat), turns in by_chat.items():
        known = lab.get((client, chat))
        spans, last = [], 0
        # Every message after the newest reply waits for the same reply, also below a notice of a machine.
        replied = max((answered for _, answered, _ in turns if answered), default=0)
        waits = [asked for asked, _, open_ in turns
                 if open_ and asked >= replied and (known or now - asked < WORKING_SECONDS)]
        busy = known[1] and now - known[2] < BUSY_SECONDS if known else bool(waits)
        for asked, answered, open_ in turns:
            end = answered or asked
            if open_ and waits and asked == min(waits):
                end = now if busy else max(asked, known[2]) if known else asked
            last = max(last, asked, answered or 0)
            if end >= start:
                spans.append([max(asked, start), end])
        if not spans:
            continue
        if known:
            doing, last = known[0], max(last, known[2])
        else:
            doing = "working" if busy else "finished its turn" if replied and not any(
                open_ and asked >= replied for asked, _, open_ in turns) else "idle"
        found.append(dict(app=client, computer=this_computer(), busy=bool(busy), doing=doing, at=last,
                          spans=joined(spans)))
    return sorted(found, key=lambda chat: (not chat["busy"], -chat["at"]))


def small_json(root, relative, limit=65536):
    """A JSON object from an ordinary file below the folder, or None."""
    path = root
    try:
        for part in Path(relative).parts:
            path = path / part
            info = path.lstat()
            if not figures.present(info):
                return None
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            return None
        data = json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def goal_file(root):
    for relative in ("research/goal.json", ".research-goal.json"):
        data = small_json(root, relative)
        if data is not None:
            text = str(data.get("goal", "")).strip()[:140]
            return text if data.get("status", "active") == "active" else ""
    return ""


def report_steps(root, day):
    """(done, of) from the newest step report of this day."""
    best = None
    health = root / ".research" / "health"
    try:
        if health.is_symlink() or health.parent.is_symlink():
            return None
        names = [p.relative_to(root) for p in health.glob("*/*.json")]
    except OSError:
        return None
    for name in names:
        data = small_json(root, name, 16384)
        try:
            at, steps, step = epoch(data["at"].replace("Z", "+00:00")), data["steps"], data["step"]
            if figures.day_of(at) != day or not isinstance(steps, list) or not steps:
                continue
            done = len(steps) if step == "done" else max(0, min(len(steps), int(step) - 1))
        except (TypeError, KeyError, ValueError, AttributeError):
            continue
        if best is None or at > best[0]:
            best = at, (done, len(steps))
    return best and best[1]


def notes_of(sources, root):
    """Every note of the project, the newest last: its work day, time, text, next step and decision."""
    state = root / sender.STATE

    def query(db):
        found = []
        for row, body in db.execute("SELECT rowid,body FROM records WHERE body IS NOT NULL"):
            data = json.loads(body)
            finding = data["finding"]
            text = data["title"] if finding in ("", "None", codex_note.OPEN["finding"]) else finding
            found.append(dict(row=row, slot=data["day"] + "/" + data["id"], day=data["day"], text=text,
                              at=notes.instant(data["updated"]).timestamp(), computer=this_computer(),
                              next="" if data["next"] == "None" else data["next"],
                              decision="" if data["decision"] == "None" else data["decision"]))
        return sorted(found, key=lambda note: (note["at"], note["row"]))     # times are whole seconds
    found = sources.read(state / "host.sqlite", "notes", query) or []
    # Which app wrote a note is only in the chat label that was noted with it.
    labels = sources.read(state / "publisher.sqlite", "controls", controls_query) or {}
    out = []
    for note in found:
        try:
            app = str(json.loads(labels.get("capture-chat/" + note["slot"], '[""]'))[0]).partition("-")[0]
        except (ValueError, IndexError, KeyError, TypeError):
            app = ""
        out.append(dict(note, app=app if app in APPS else ""))
    return out


def latest_note(sources, root):
    """The newest note of the project: its finding, or its title if there is no finding."""
    found = notes_of(sources, root)
    return {key: found[-1][key] for key in ("text", "at", "computer")} if found else None


def newest_figure(root, day):
    """The newest figure of the day with a small picture of it."""
    import figure_days      # both read this module too
    import research_day
    found = figures.newest(root, day)
    if found:
        try:
            found["picture"] = figure_days.newest_picture(root, research_day.store_of(root), found["path"], found["at"])
        except OSError:
            found["picture"] = None
    return found


class Feed:
    def __init__(self, peek=peek):
        self.peek = peek
        self.sources = Sources()
        self.note_sources = Sources()   # used by the slow thread only
        self.lock = threading.Lock()
        self.modes, self.slow, self.watched_since = {}, {}, {}
        self.folders = {}               # path -> alias, as last read
        self.index, self.registry = {}, {}
        self.snapshot = None
        self.collector = self.refresher = None

    def live(self, key_of, issues=()):
        """The data of SPEC 9, or None before the first reading is done. Waits 0.2 seconds at most.

        key_of gives the handle of a folder, issues maps a folder to the problem that the folder list found.
        """
        with self.lock:
            if not (self.collector and self.collector.is_alive()):
                self.collector = threading.Thread(target=self.collect, args=(dict(issues),), daemon=True)
                self.collector.start()
            collector = self.collector
        collector.join(ANSWER_SECONDS)
        data = self.snapshot
        if data is None:
            return None
        folders = []
        for item in data["folders"]:
            path = item["path"]
            folder = {k: v for k, v in item.items() if k != "path"}
            folders.append(dict(folder, key=key_of(path)))
        return dict(data, folders=folders)

    def known(self):
        """The selected and the registered folders, without those of the exclusive basic sender."""
        home = Path.home()
        index = self.sources.read(home / ".project-monitor-gui" / "selected.sqlite", "index", index_query)
        registry = self.sources.read(home / ".project-monitor-sender" / "registry.sqlite", "registry", registry_query)
        self.index = index if index is not None else {}
        self.registry = registry if registry is not None else {}
        folders = {path: self.registry.get(path, {}).get("alias") or self.index.get(path, "")
                   for path in set(self.index) | set(self.registry)
                   if not self.registry.get(path, {}).get("exclusive")}
        return dict(sorted(folders.items(), key=lambda item: item[0].casefold()))

    def collect(self, issues):
        now = time.time()
        day = figures.day_of(now)
        start = figures.midnight(day)
        lab = self.sources.read(Path.home() / ".research-lab" / "v5" / "live.sqlite3", "lab", sessions_query)
        sessions, activity = lab or ({}, {})
        folders, off, watched = [], [], []
        for path, alias in self.known().items():
            root = Path(path)
            name = alias or root.name
            try:
                mode = self.peek(root)
            except Exception:       # one folder that cannot be read must not empty the page
                mode = None
            mode = self.modes[path] = mode or self.modes.get(path)
            if not mode:        # never read since this service started: say so instead of leaving it out
                text = issues.get(path) or ("Folder cannot be read" if root.is_dir() else "Folder not found")
                folders.append(dict(path=path, name=name, mode="", pending="", sent=None, next=None, goal=None,
                                    chats=[], figure=None, latest=None, issues=[dict(text=text, do="mode")]))
                continue
            if mode["mode"] == "off" and mode.get("pending") != "recording":
                off.append(name)
                self.watched_since[path] = None
                continue
            watched.append(path)
            if path in self.watched_since and self.watched_since[path] is None:
                self.watched_since[path] = now      # switched on while this service runs
            self.watched_since.setdefault(path, 0)
            try:
                folders.append(self.folder(root, name, mode, issues.get(path), sessions, activity, now, day, start))
            except Exception:       # a damaged store: keep what this folder showed last
                folders.extend(f for f in (self.snapshot or {}).get("folders", ()) if f["path"] == path)
        self.snapshot = dict(at=now, day=day, folders=folders, off=off)
        self.refresh_slow(watched, day, now)

    def folder(self, root, name, choice, issue, sessions, activity, now, day, start):
        path = str(root)
        entry = self.registry.get(path, {})
        mode, pending, site = choice["mode"], choice.get("pending", ""), choice.get("site", "")
        minutes = choice.get("minutes")
        sent = entry.get("sent")
        following = sent + 60 * minutes if sent and minutes else None
        state = root / sender.STATE
        since = datetime.fromtimestamp(start - 86400, timezone.utc).isoformat()    # the hooks store UTC
        turns = self.sources.read(root / hooks.DB, "turns", turns_query(since))
        controls, rows, silent = turns or ({}, [], [])
        key = os.path.normcase(path)
        try:
            listed = chats(rows, state, sessions.get(key, []), now, start)
        except (ValueError, TypeError):
            listed = []

        problems = []

        def problem(text, do=None):
            problems.append({"text": text, "do": do})
        if not root.is_dir():
            issue = issue or "Folder not found"
        if issue:
            problem(issue, "mode")
        if site in NOTICES:
            problem(NOTICES[site])
        connected = entry.get("connected")
        if entry and not connected and mode != "off":
            problem("Not connected yet", "connect")
        if (connected and mode != "off" and site != "paused" and following and now - following > LATE_SECONDS
                and now - (self.watched_since.get(path) or 0) > LATE_SECONDS):
            when = datetime.fromtimestamp(sent)
            said = when.strftime("%H:%M") if when.date() == datetime.fromtimestamp(now).date() else (
                f"{when.day} {when:%b %H:%M}")
            problem(f"Not sent since {said}", "send_now")
        values = self.sources.read(state / "publisher.sqlite", "controls", controls_query)
        if values and mode == "chat":
            stamps = relay.consent_stamps(Controls(values))     # chats of an earlier period can still wait
            count = self.sources.read(root / hooks.DB, "aside/" + "/".join(stamps), aside_query(stamps)) if stamps else 0
            if count:
                problem(f'{count} message{"" if count == 1 else "s"} set aside', "aside")
            if "antigravity" in controls and values.get(relay.REFUSED + "antigravity"):
                problem("Chats of Antigravity wait for the website")
        if mode != "off" and silent:
            asked = " and ".join(APPS[c] for c in silent if c != "antigravity")
            if asked:
                problem(f"Approve the hooks in {asked}: /hooks")
            if "antigravity" in silent:
                problem("Open and trust the folder in Antigravity")

        slow = self.slow.get(path) or {}
        fresh = slow.get("day") == day
        goal = slow.get("goal", "") if fresh else ""
        steps = slow.get("steps") if fresh else None
        seen = activity.get(key)
        if seen and figures.day_of(seen[2]) == day:
            goal = seen[0] or goal
            counted = re.match(r"(\d+)/(\d+)", seen[1])
            if counted:
                steps = int(counted[1]), int(counted[2])
        done, of = steps or (0, 0)
        import exchange     # it imports this module
        # The chats of other computers on the same repository, from the copies. No network.
        listed = listed + [chat for status in exchange.others(root, day) for chat in status["chats"]]
        return dict(path=path, name=name, mode=mode, pending=pending, sent=sent, next=following,
                    goal=dict(text=goal, done=done, of=of) if goal else None, chats=listed,
                    figure=slow.get("figure") if fresh else None, latest=slow.get("latest"), issues=problems)

    def refresh_slow(self, watched, day, now):
        clock = time.time()     # not `now`: a reading may have ended since. Set back, the clock makes all due.
        due = [p for p in watched if not 0 <= clock - self.slow.get(p, {}).get("read", 0) < SLOW_SECONDS
               or self.slow[p]["day"] != day]
        if due and not (self.refresher and self.refresher.is_alive()):
            self.refresher = threading.Thread(target=self.read_slow, args=(due, day), daemon=True)
            self.refresher.start()

    def read_slow(self, paths, day):
        for path in paths:
            root = Path(path)
            last = self.slow.get(path, {})
            item = dict(read=time.time(), day=day, goal="", steps=None, figure=None, latest=last.get("latest"))
            try:
                if root.is_dir() and root.resolve() == root:
                    item["goal"] = goal_file(root)
                    item["steps"] = report_steps(root, day)
                    item["figure"] = newest_figure(root, day)
                    item["latest"] = latest_note(self.note_sources, root)
            except Exception:       # keep the page, try again in half a minute
                pass
            self.slow[path] = item
